# Doors audits

Most tests here run in CI's Ubuntu job, which sets `RR_TEST_PG_DSN` and `RR_TEST_PG_TENANT_DSN`
(see `docs/development/doors/tenant-isolation-postgres.md`). The ones below need servers set up for
the audit, so CI runs none of each or only its `RR_TEST_PG_DSN` cases. Run them by hand before a
change to the gate, the doors' TLS or sign-in, the SQL scanner or the graph door. Each skips without
its variables.

| File                               | What it checks                                                                                                | Needs                                                                                                      |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `test_gate_auth_live.py`           | The gate's upstream login against a real server: SCRAM-SHA-256(-PLUS), MD5, `require_auth`, `channel_binding` | `RR_AUDIT_AUTH_HOST`, `RR_AUDIT_AUTH_SCRAM_PW`, `RR_AUDIT_AUTH_MD5_PW`                                     |
| `test_gate_tls_live.py`            | The gate's upstream TLS against real servers, every `sslmode`, and no downgrade to a server without TLS       | `RR_AUDIT_TLS_HOST`, `RR_AUDIT_NOTLS_HOST`, `RR_AUDIT_TLS_CA`, `RR_AUDIT_TLS_OTHER_CA`                     |
| `test_scanner_differential.py`     | The SQL scanner's one-statement verdict against PostgreSQL's own lexer                                        | `RR_AUDIT_PG_TRUST` (a trust-auth server the audit owns); `RR_AUDIT_FUZZ_N`, `RR_AUDIT_FUZZ_SEED` optional |
| `test_graph_door_reach.py`         | No call the database door refuses runs through the graph door; one large value is bounded                     | `RR_AUDIT_GRAPH_DSN_A`, `RR_AUDIT_GRAPH_DSN_B` (AGE tenant databases)                                      |
| `test_refusal_pins_nothing.py`     | A refusal raised mid-fetch keeps nothing it fetched, on every door                                            | `RR_TEST_PG_DSN`, `RR_AUDIT_GRAPH_DSN_A`                                                                   |
| `test_binding_end_closes_doors.py` | A binding's end closes its doors                                                                              | `RR_TEST_PG_DSN`, `RR_AUDIT_PG_ADMIN_DSN`                                                                  |
| `test_cancel_each_step.py`         | A cancel landing at each step of an operation, and the state it leaves                                        | `RR_TEST_PG_DSN`, `RR_AUDIT_PG_ADMIN_DSN`                                                                  |
| `test_time_and_state.py`           | What the node is told when its connection ends, and that the transaction cap is always given back             | `RR_TEST_PG_DSN`, `RR_AUDIT_PG_ADMIN_DSN`, `RR_AUDIT_PG_DSN_POOLED`                                        |

`test_gate_port_exclusive.py` (no other process can take the gate's loopback port) runs in the Ubuntu job; the
Windows run that `pg_gate.py` cites, where the exclusive bind lives, is by hand with `RR_TEST_PG_DSN` set.

```bash
export RR_AUDIT_TLS_HOST=...   # and the rest for the files you run
./builder ai:test --pytest="tests/ai/egress/doors/audit/test_gate_tls_live.py"
```
