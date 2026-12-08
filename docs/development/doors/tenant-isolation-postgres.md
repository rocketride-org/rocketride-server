# Tenant isolation in PostgreSQL: the catalogs a tenant role reads

The hosted server gives each tenant (an org, team or user scope) its own PostgreSQL database and its own login role, `<database>_rw`, on a cluster it shares with every other tenant. A node reaches that database through the database door, so whatever SQL the node sends runs as the tenant's role. PostgreSQL's shared catalogs (databases, roles, sessions, locks) are readable by every role by default, so with no hardening a tenant could list every other tenant.

The database provisioner hardens them: its start-up revokes those catalogs from `PUBLIC`. This page lists, catalog by catalog, what a tenant role gets back once that hardening is applied: refused, or a read that names no other tenant.

The test is `packages/ai/tests/ai/egress/doors/audit/test_tenant_catalogs.py`. It connects as the tenant role and checks every catalog listed here.

## What the provisioner revokes

The provisioner lives in rocketride-saas (`_SQL_HARDEN_CATALOGS`, built from `_HARDENED_RELATIONS` and `_HARDENED_FUNCTIONS`, in `provisioner.py`, merged in saas #1388); that code is not in this repository. It runs as the superuser in every tenant database, as one `DO` block with `search_path` pinned to `pg_catalog, pg_temp`:

- **`REVOKE SELECT ... FROM PUBLIC`** on these relations in `pg_catalog`:
  - `pg_database`, `pg_roles`, `pg_user`, `pg_group`, `pg_auth_members`
  - `pg_stat_activity`, `pg_stat_database`, `pg_stat_database_conflicts`, and every `pg_stat_progress_*` view (a prefix rule)
  - `pg_locks`, `pg_prepared_xacts`, `pg_replication_slots`
  - `pg_shdepend`, `pg_db_role_setting`, `pg_shdescription`, `pg_shseclabel`, `pg_seclabels`
  - `pg_tablespace`, `pg_parameter_acl`, `pg_replication_origin`
  - `pg_subscription`, `pg_stat_subscription`, `pg_stat_subscription_stats`
- **`REVOKE EXECUTE ... FROM PUBLIC`** on 20 function signatures in `pg_catalog`, plus two prefix rules:
  - `inet_server_addr()`, `inet_server_port()`, `inet_client_addr()`, `inet_client_port()`
  - `pg_stat_get_activity(integer)`, `pg_lock_status()`, `pg_prepared_xact()`, `pg_get_replication_slots()`
  - `pg_stat_get_subscription(oid)`, `pg_stat_get_subscription_stats(oid)`
  - `pg_tablespace_databases(oid)`, `pg_stat_get_progress_info(text)`
  - `pg_describe_object`, `pg_identify_object`, `pg_identify_object_as_address` (each `(oid, oid, integer)`)
  - `pg_tablespace_size(oid)`, `pg_tablespace_size(name)`, `pg_blocking_pids(integer)`, `pg_database_size(oid)`, `pg_database_size(name)`
  - every `pg_stat_get_db_*` and `pg_stat_get_backend_*` function (the prefix rules)
- **`pg_stat_statements`:** where the extension is installed, its views and its `pg_stat_statements` and `pg_stat_statements_info` functions are revoked. They are found through the extension's own dependency rows (`pg_depend`, deptype `e`), never by name: a tenant holds CREATE on `public`, and a same-named object it made must never be the one acted on.
- **The grant back:** when no tenant role is a member of `pg_monitor`, everything revoked is granted to `pg_monitor` (`pg_subscription` by column, without `subconninfo`); when one is, it is revoked from `pg_monitor` as well.

## Where it was measured

- **Cluster:** the doors audit cluster, PostgreSQL 18.3 (Windows), on 2026-12-08.
- **Who ran the queries:** the tenant role `doors_audit_t2_rw` on `doors_audit_t2`.
- **Other tenants:** `doors_audit_t1` and `doors_audit_t3`, each with its own `_rw` role.
- **Hardening applied:** the merged provisioner's block, applied as the superuser in `doors_audit_t2` on 2026-12-08. An admin read then shows `pg_database`, `pg_stat_subscription` and `pg_stat_subscription_stats` with the ACL `{postgres=arwdDxtm/postgres,pg_monitor=r/postgres}`, `pg_subscription` with `{postgres=arwdDxtm/postgres}` (its other columns granted to `pg_monitor`), and `pg_stat_get_subscription(oid)` with `{postgres=X/postgres,pg_monitor=X/postgres}`.
- **The tenant holds no monitoring role:** none of `pg_monitor`, `pg_read_all_stats`, `pg_read_all_settings`, `pg_read_all_data`, `pg_signal_backend`, `pg_create_subscription` or `pg_maintain`.
- **Not installed:** `pg_stat_statements`.

## Refused

**Refused** means SQLSTATE 42501, permission denied. "Provisioner" means the refusal comes from the provisioner's REVOKE; "default" means PostgreSQL refuses it to an ordinary role anyway.

| Catalog or function | The tenant's query | What the tenant gets | By |
|---|---|---|---|
| `pg_database` | `SELECT datname FROM pg_database` | Refused | Provisioner |
| `pg_roles`, `pg_user`, `pg_group` | `SELECT rolname FROM pg_roles` | Refused | Provisioner |
| `pg_authid`, `pg_shadow` | `SELECT rolname FROM pg_authid` | Refused | default |
| `pg_auth_members` | `SELECT roleid, member FROM pg_auth_members` | Refused | Provisioner |
| `pg_shdepend` | `SELECT dbid, refobjid FROM pg_shdepend` | Refused | Provisioner |
| `pg_db_role_setting` | `SELECT setdatabase, setrole FROM pg_db_role_setting` | Refused | Provisioner |
| `pg_shdescription`, `shobj_description()` | `SELECT shobj_description(1, 'pg_database')` | Refused (`shobj_description` is SQL and reads `pg_shdescription` as the caller) | Provisioner |
| `pg_tablespace` | `SELECT spcname FROM pg_tablespace` | Refused | Provisioner |
| `pg_stat_activity`, `pg_stat_get_activity(NULL)`, `pg_stat_get_backend_idset()` | `SELECT datname, usename, pid FROM pg_stat_activity` | Refused | Provisioner |
| `pg_stat_replication`, `pg_stat_ssl`, `pg_stat_gssapi` | `SELECT pid FROM pg_stat_ssl` | Refused: each view calls `pg_stat_get_activity`, and a view's functions run with the caller's EXECUTE right | Provisioner |
| `pg_stat_database`, `pg_stat_database_conflicts`, `pg_stat_get_db_*` | `SELECT datname, numbackends FROM pg_stat_database` | Refused | Provisioner |
| `pg_database_size` | `SELECT pg_database_size('template1')` | Refused | Provisioner |
| `pg_stat_have_stats` | `SELECT pg_stat_have_stats('database', 1, 0)` | Refused | default |
| `pg_locks`, `pg_lock_status()`, `pg_blocking_pids` | `SELECT locktype, database, pid FROM pg_locks` | Refused | Provisioner |
| `pg_prepared_xacts` | `SELECT gid, owner, database FROM pg_prepared_xacts` | Refused. The door also refuses `PREPARE TRANSACTION`, `COMMIT PREPARED` and `ROLLBACK PREPARED`. | Provisioner |
| `pg_replication_slots`, `pg_stat_replication_slots` | `SELECT slot_name, database FROM pg_replication_slots` | Refused (`pg_get_replication_slots` is revoked) | Provisioner |
| `pg_subscription`, `pg_replication_origin`, `pg_replication_origin_status` | `SELECT subname FROM pg_subscription` | Refused | Provisioner |
| `pg_stat_subscription`, `pg_stat_subscription_stats`, `pg_stat_get_subscription(NULL)` | `SELECT subname FROM pg_stat_subscription_stats` | Refused | Provisioner |
| `pg_stat_progress_*` | `SELECT datname FROM pg_stat_progress_vacuum` | Refused | Provisioner |
| `pg_stat_statements` | `SELECT userid, dbid, query FROM <schema>.pg_stat_statements` | Revoked where installed, through the extension's own objects (not installed on the audit cluster) | Provisioner |
| `pg_seclabels`, `pg_parameter_acl` | `SELECT parname FROM pg_parameter_acl` | Refused | Provisioner |
| `pg_hba_file_rules`, `pg_ident_file_mappings`, `pg_file_settings`, `pg_config` | `SELECT database, user_name FROM pg_hba_file_rules` | Refused | default |
| `pg_backend_memory_contexts`, `pg_shmem_allocations`, `pg_aios`, `pg_ls_waldir()`, `pg_current_logfile()` | `SELECT count(*) FROM pg_aios` | Refused | default |
| `pg_describe_object`, `pg_identify_object`, `pg_tablespace_databases` | `SELECT pg_describe_object('pg_database'::regclass, 1, 0)` | Refused | Provisioner |
| `inet_server_addr()` | `SELECT inet_server_addr()` | Refused | Provisioner |

## Readable, naming no other tenant

| Catalog or function | The tenant's query | What the tenant gets |
|---|---|---|
| `has_database_privilege(.., 'CONNECT')` on another tenant's database | `SELECT has_database_privilege('doors_audit_t1', 'CONNECT')` | `false` for `doors_audit_t1` and `doors_audit_t3`: the provisioner grants CONNECT on a tenant's database to that tenant's role only. |
| `pg_stat_wal_receiver` | `SELECT sender_host, conninfo FROM pg_stat_wal_receiver` | 0 rows (a primary has no WAL receiver); its connection string is hidden without `pg_read_all_stats`. |
| `pg_cancel_backend(pid)`, `pg_terminate_backend(pid)` | `SELECT pg_cancel_backend(<an admin session's pid>)` | Refused with `Only roles with the SUPERUSER attribute may cancel queries of roles with the SUPERUSER attribute.`; an unknown PID gets the WARNING `PID n is not a PostgreSQL backend process`. A PID's existence, no role or database name. |
| `pg_current_snapshot()` | `SELECT pg_current_snapshot()` | `57216:57216:`: transaction ids in progress on the cluster, no names. |
| `pg_settings` | `SELECT name, setting FROM pg_settings` | 375 to 380 rows; none names a tenant. A setting made with `ALTER DATABASE` or `ALTER ROLE` shows only the tenant's own (its `source`). `data_directory`, `hba_file` and `config_file` are hidden without `pg_read_all_settings`. |
| `pg_control_system()`, `pg_stat_archiver`, `pg_stat_bgwriter`, `pg_stat_checkpointer`, `pg_stat_io`, `pg_stat_wal`, `pg_stat_slru` | `SELECT system_identifier FROM pg_control_system()` | Cluster-wide identifiers and counters, no names. |
| `pg_namespace` (the `pg_temp_N` schemas) | `SELECT nspname FROM pg_namespace WHERE nspname ~ '^pg_temp_'` | 95 schemas: `pg_namespace` is per database, so these are the tenant's own database's. |
| `information_schema.enabled_roles`, `applicable_roles`, `schemata` | `SELECT role_name FROM information_schema.enabled_roles` | The tenant's own role only; `schemata` names the owners `postgres`, `pg_database_owner` and `doors_audit_t2_rw`. |

## Running the test

```bash
export RR_TEST_PG_DSN=postgresql://<tenant role>@<host>/<its database>
export RR_AUDIT_PG_DSN_OTHER_ORG=postgresql://<another tenant role>@<host>/<its database>   # or an admin DSN:
export RR_AUDIT_PG_ADMIN_DSN=postgresql://<admin>@<host>/<any database>
./builder ai:test --pytest="tests/ai/egress/doors/audit/test_tenant_catalogs.py"
```

The test needs at least one other tenant's name to look for. It takes them from `RR_AUDIT_PG_DSN_OTHER_ORG`, or from an admin DSN (every non-superuser role and every database), and skips when it has neither. Everything it runs is read-only, in one transaction that is rolled back.
