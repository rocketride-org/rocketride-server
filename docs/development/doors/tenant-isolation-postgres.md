---
description: "How the hosted server gives each tenant its own PostgreSQL database and login role, and how a node reaches that database."
---

# Tenant isolation in PostgreSQL: the catalogs a tenant role is refused

The hosted server gives each tenant (an org, team or user scope) its own PostgreSQL database and its own login role on a cluster it shares with every other tenant. A node reaches that database through the database door, so whatever SQL the node sends runs as the tenant's role. PostgreSQL's shared catalogs (databases, roles, sessions, locks) are readable by every role by default.

The database provisioner hardens them: its start-up revokes those catalogs from `PUBLIC`. This page lists what a tenant role is refused once that hardening is applied.

The test is `packages/ai/tests/ai/doors/audit/test_tenant_catalogs.py`. It connects as the tenant role and checks that every catalog and function in the table below is refused with SQLSTATE 42501.

## What the provisioner revokes

The provisioner is part of the hosted service, not of this repository. It runs as the superuser in every tenant database, as one `DO` block with `search_path` pinned to `pg_catalog, pg_temp`:

- **`REVOKE SELECT ... FROM PUBLIC`** on these relations in `pg_catalog`:
  - `pg_database`, `pg_roles`, `pg_user`, `pg_group`, `pg_auth_members`
  - `pg_stat_activity`, `pg_stat_database`, `pg_stat_database_conflicts`, and every `pg_stat_progress_*` view (a prefix rule)
  - `pg_locks`, `pg_prepared_xacts`, `pg_replication_slots`
  - `pg_shdepend`, `pg_db_role_setting`, `pg_shdescription`, `pg_shseclabel`, `pg_seclabels`
  - `pg_tablespace`, `pg_parameter_acl`, `pg_replication_origin`
  - `pg_subscription`, `pg_stat_subscription`, `pg_stat_subscription_stats`
- **`REVOKE EXECUTE ... FROM PUBLIC`** on these functions in `pg_catalog`, plus two prefix rules:
  - `inet_server_addr()`, `inet_server_port()`, `inet_client_addr()`, `inet_client_port()`
  - `pg_stat_get_activity(integer)`, `pg_lock_status()`, `pg_prepared_xact()`, `pg_get_replication_slots()`
  - `pg_stat_get_subscription(oid)`, `pg_stat_get_subscription_stats(oid)`
  - `pg_tablespace_databases(oid)`, `pg_stat_get_progress_info(text)`
  - `pg_describe_object`, `pg_identify_object`, `pg_identify_object_as_address` (each `(oid, oid, integer)`)
  - `pg_tablespace_size(oid)`, `pg_tablespace_size(name)`, `pg_blocking_pids(integer)`, `pg_database_size(oid)`, `pg_database_size(name)`
  - every `pg_stat_get_db_*` and `pg_stat_get_backend_*` function (the prefix rules)
- **`pg_stat_statements`:** where the extension is installed, its views and functions are revoked. They are found through the extension's own dependency rows, never by name, so an object a tenant created with the same name is never the one acted on.
- **The grant back:** what is revoked is granted to `pg_monitor`, which no tenant role holds.

A tenant role holds none of `pg_monitor`, `pg_read_all_stats`, `pg_read_all_settings`, `pg_read_all_data`, `pg_signal_backend`, `pg_create_subscription` or `pg_maintain`; the test checks that too.

## Refused

Each row was refused with SQLSTATE 42501, permission denied, when run as a tenant role on PostgreSQL 18.3 with the hardening applied. "Provisioner" means the refusal comes from the provisioner's REVOKE; "default" means PostgreSQL refuses it to an ordinary role anyway.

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
| `pg_seclabels`, `pg_parameter_acl` | `SELECT parname FROM pg_parameter_acl` | Refused | Provisioner |
| `pg_hba_file_rules`, `pg_ident_file_mappings`, `pg_file_settings`, `pg_config` | `SELECT database, user_name FROM pg_hba_file_rules` | Refused | default |
| `pg_backend_memory_contexts`, `pg_shmem_allocations`, `pg_aios`, `pg_ls_waldir()`, `pg_current_logfile()` | `SELECT count(*) FROM pg_aios` | Refused | default |
| `pg_describe_object`, `pg_identify_object`, `pg_identify_object_as_address`, `pg_tablespace_databases` | `SELECT pg_describe_object('pg_database'::regclass, 1, 0)` | Refused | Provisioner |
| `inet_server_addr()` | `SELECT inet_server_addr()` | Refused | Provisioner |

Another tenant's database also refuses the tenant role's `CONNECT`.

## Running the test

```bash
export RR_TEST_PG_TENANT_DSN=postgresql://<tenant role>@<host>/<its database>
export RR_AUDIT_PG_DSN_OTHER_ORG=postgresql://<another tenant role>@<host>/<its database>   # optional
./builder ai:run-pytest-doors --pytest=-k --pytest=test_tenant_catalogs
```

That step builds nothing: on a fresh checkout run `./builder ai:build nodes:build` first.

`RR_TEST_PG_TENANT_DSN` is the tenant role the checks run as, never a superuser; the test skips without it. It is its own variable because `RR_TEST_PG_DSN`, which the other live database tests read, may be a superuser (the CI container's is). On a test server, `packages/ai/tests/ai/doors/audit/tenant_provision.sql` makes two tenants with this hardening applied (CI runs it), and `doors_audit_t1_rw` on `doors_audit_t1` is the tenant role. `RR_AUDIT_PG_DSN_OTHER_ORG` names another tenant's database for the `CONNECT` check, which skips without it; the test never connects with it. Everything the test runs is read-only, in one transaction that is rolled back. A catalog that first appeared in a later PostgreSQL version than the server's is treated as absent only on that older server; on every other server each one must be refused with 42501.
