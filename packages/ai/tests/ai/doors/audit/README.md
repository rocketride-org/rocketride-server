# Doors audits

Most tests here run in CI's Ubuntu job, which sets `RR_TEST_PG_DSN` and `RR_TEST_PG_TENANT_DSN`
(see `docs/development/doors/tenant-isolation-postgres.md`). The ones below need servers set up for
the audit, so CI runs none of each or only its `RR_TEST_PG_DSN` cases. Run them by hand before a
change to the SQL scanner, the graph door or how a binding's doors end. Each skips without
its variables.

| File                           | What it checks                                                                                    | Needs                                                                                                      |
| ------------------------------ | ------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `test_scanner_differential.py` | The SQL scanner's one-statement verdict against PostgreSQL's own lexer                            | `RR_AUDIT_PG_TRUST` (a trust-auth server the audit owns); `RR_AUDIT_FUZZ_N`, `RR_AUDIT_FUZZ_SEED` optional |
| `test_graph_door_reach.py`     | No call the database door refuses runs through the graph door; one large value is bounded         | `RR_AUDIT_GRAPH_DSN_A`, `RR_AUDIT_GRAPH_DSN_B` (AGE tenant databases)                                      |
| `test_cancel_each_step.py`     | A cancel landing at each step of an operation, and the state it leaves                            | `RR_TEST_PG_DSN`, `RR_AUDIT_PG_ADMIN_DSN`                                                                  |
| `test_time_and_state.py`       | What the node is told when its connection ends, and that the transaction cap is always given back | `RR_TEST_PG_DSN`, `RR_AUDIT_PG_ADMIN_DSN`, `RR_AUDIT_PG_DSN_POOLED`                                        |

```bash
export RR_AUDIT_PG_TRUST=...   # and the rest for the files you run
./builder ai:test --pytest="tests/ai/doors/audit/test_scanner_differential.py"
```
