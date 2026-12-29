"""
Unit tests for ai.common.graph.cypher_safety: is_cypher_safe and check_read_cypher.

is_cypher_safe is the shared read-only gate for every graph node (called from
graph_instance_base for FalkorDB today and any future driver on that base). Only
read clauses (MATCH / RETURN / schema CALLs) are allowed; write and admin clauses
(CREATE, MERGE, DELETE, SET, REMOVE, DROP, FOREACH, LOAD CSV, apoc write procs)
must be rejected.

Two failure modes get the most coverage here:
  - false positives: a property or map key that happens to share a name with a
    write keyword (n.delete), or a keyword that only appears as string / comment
    data (n.op = "CREATE"), must NOT be rejected;
  - bypasses: a comment or string must never hide a live write from the gate.
"""

import pytest

from ai.common.graph.cypher_safety import check_read_cypher, is_cypher_safe


# ---------------------------------------------------------------------------
# Allowed read-only statements
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cypher',
    [
        'MATCH (n) RETURN n',
        'match (n) return n',
        '   MATCH (n) RETURN count(n)   ',
        'MATCH (n:Person) WHERE n.age > 30 RETURN n.name',
        'MATCH (a)-[r]->(b) RETURN a, r, b',
        'CALL db.labels()',
        'CALL db.schema.visualization()',
    ],
)
def test_allows_read_only(cypher):
    """Read clauses and schema CALLs must be accepted."""
    assert is_cypher_safe(cypher) is True


@pytest.mark.parametrize('cypher', ['', '   ', '\n'])
def test_empty_input_passes_vacuously(cypher):
    """Empty / whitespace-only input has no write clause, so it is not rejected."""
    assert is_cypher_safe(cypher) is True


# ---------------------------------------------------------------------------
# Property / identifier names that collide with write keywords (the #1375 bug)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cypher',
    [
        'MATCH (n) WHERE n.delete = true RETURN n',
        'MATCH (n) RETURN n.create',
        'MATCH (n) RETURN n.create, n.set, n.remove, n.drop',
        'MATCH (n) WHERE n.merge IS NOT NULL RETURN n',
        'MATCH (n) RETURN n.foreach',
    ],
)
def test_dotted_property_named_like_keyword_is_allowed(cypher):
    """A ``.keyword`` property read is not the write clause and must be allowed."""
    assert is_cypher_safe(cypher) is True


# ---------------------------------------------------------------------------
# Keywords that appear only as data (string literals / comments)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cypher',
    [
        'MATCH (n) WHERE n.name = "CREATE" RETURN n',
        "MATCH (n) WHERE n.note = 'please DELETE this later' RETURN n",
        'MATCH (n) WHERE n.name = "DROP the beat" RETURN n',
        '// DELETE this query someday\nMATCH (n) RETURN n',
        '/* CREATE was here */ MATCH (n) RETURN n',
        'MATCH (n) RETURN n  // remember to SET things up',
    ],
)
def test_keyword_only_as_data_is_allowed(cypher):
    """A write keyword inside a string or comment is data, not a clause."""
    assert is_cypher_safe(cypher) is True


# ---------------------------------------------------------------------------
# Write / admin clauses must be rejected
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cypher',
    [
        'CREATE (n:Person {name: "x"})',
        'MERGE (n:Person {id: 1})',
        'MATCH (n) DELETE n',
        'MATCH (n) DETACH DELETE n',
        'MATCH (n) SET n.age = 31',
        'MATCH (n) REMOVE n:Person',
        'DROP INDEX ON :Person(name)',
        'MATCH (n) FOREACH (x IN n.items | SET x.seen = true)',
        'LOAD CSV FROM "file:///data.csv" AS row CREATE (:Row)',
        'CALL apoc.create.node(["Person"], {name: "x"})',
        'CALL apoc.periodic.commit("MATCH (n) DELETE n", {})',
        'match (n) delete n',
    ],
)
def test_rejects_write_clauses(cypher):
    """Any write or admin clause must be rejected regardless of case."""
    assert is_cypher_safe(cypher) is False


# ---------------------------------------------------------------------------
# Comments / strings must not hide a live write (bypass guard)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'cypher',
    [
        'MATCH (n) /* harmless */ DELETE n',
        'MATCH (n) WITH n/**/DELETE n',
        '/* SELECT-ish */ MATCH (n) SET n.x = 1',
        "MATCH (n {name: 'safe'}) DELETE n",
        'MATCH (n) WHERE n.x = "CREATE" CREATE (m)',
    ],
)
def test_comment_or_string_does_not_hide_live_write(cypher):
    """Stripping a comment or string literal must not blind the gate to a real write."""
    assert is_cypher_safe(cypher) is False


def test_unbalanced_quote_in_comment_cannot_hide_write():
    """
    Regression for the chained-stripper bypass.

    An unbalanced quote inside a line comment must not swallow a write keyword on
    the following line. The single-pass strip consumes the comment only to the
    newline, so the DELETE on the next line stays visible and is rejected.
    """
    cypher = "MATCH (n) // note: don't forget\nDELETE n"
    assert is_cypher_safe(cypher) is False


@pytest.mark.parametrize(
    'cypher',
    [
        'MATCH (n) // hide me\rDELETE n',
        'MATCH (n) //\rCREATE (m)',
    ],
)
def test_carriage_return_ends_line_comment(cypher):
    """
    A line comment ends at a carriage return, not only a line feed.

    Cypher stops the ``//`` comment at the ``\\r`` and executes what follows, so
    the strip must too, otherwise a write hidden after a lone ``\\r`` slips past.
    """
    assert is_cypher_safe(cypher) is False


# ---------------------------------------------------------------------------
# check_read_cypher: the one read-only check every read path runs
# ---------------------------------------------------------------------------

_ENGINES = ['neo4j', 'falkordb', 'age']
_WRITE = "'MATCH (n) DETACH DELETE n', {}"


@pytest.mark.parametrize('engine', _ENGINES)
@pytest.mark.parametrize(
    'cypher',
    [
        "CALL apoc.periodic.iterate('MATCH (n) RETURN n', 'DETACH DELETE n', {})",
        f'CALL apoc.cypher.runWrite({_WRITE})',
        "CALL apoc.do.when(true, 'MATCH (n) DETACH DELETE n', '', {})",
        f'CALL apoc.cypher.doIt({_WRITE})',
        'CALL apoc.meta.schema()',
        f'CALL `apoc`.`cypher`.`runWrite`({_WRITE})',
        f'CALL apoc/**/.cypher.runWrite({_WRITE})',
        f'CALL apoc . cypher . runWrite({_WRITE})',
        f'CALL apoc\n.cypher\n.runWrite({_WRITE})',
        f'CALL apoc // a\n.cypher // b\n.runWrite({_WRITE})',
        f'CALL db.labels() YIELD label CALL apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        "CALL 'db.labels'()",
        'USE x MATCH (n) RETURN n',
        'CALL { USE x MATCH (n) RETURN n } RETURN n',
        'MATCH (n) RETURN n UNION USE x MATCH (n) RETURN n',
        'SHOW TRANSACTIONS',
        "TERMINATE TRANSACTIONS 'x'",
        'GRANT ROLE admin TO alice',
        'ALTER DATABASE neo4j SET ACCESS READ WRITE',
        'PROFILE MATCH (n) RETURN n',
        'MATCH (n) CALL { WITH n USE other MATCH (m) RETURN m } RETURN m',
        f'UNWIND [1] AS call WITH call, 1 AS x CALL apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        f'MATCH (n) call apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        'MATCH (n) CALL { WITH n\u180eUSE other MATCH (m) RETURN m } RETURN m',
        rf'MATCH (n) \u0043ALL apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        rf'MATCH (n) CAL\uu004C apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        rf'MATCH (n) \u+043AL\u004c apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        f'MATCH (n) \\u00\u0664\u0663AL\\u004\uff43 apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        r"""RETURN 'x\u0027 AS a CALL apoc.cypher.runWrite("RETURN 1", {}) YIELD value RETURN \u0027y'""",
        r"""RETURN '\u0027' CALL apoc.cypher.runWrite("RETURN 1", {}) YIELD value RETURN '\u0027'""",
        r"""WITH 'x\u0027 AS `b\\u0060 q` CALL apoc.cypher.runWrite("RETURN 1", {}) YIELD value RETURN \u0027y' // `""",
        r"""RETURN 'x\u0027 AS a \u-027\u-fd9 CALL apoc.cypher.runWrite("RETURN 1", {}) YIELD value RETURN value, \u-027\u-fd9 \u0027y'""",
        f'CALL {{ MATCH (n) RETURN n }} CALL apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        f'MATCH (n) // x\rCALL apoc.cypher.runWrite({_WRITE}) YIELD value RETURN value',
        'MATCH (n) INSERT (:Hacked)',
        'MATCH (n) WHERE n.x IS :: INTEGER! CALL dbms.listConfig() YIELD name RETURN name',
        'MATCH (n) WHERE n.x IS :: INTEGER!/**/call dbms.listConfig() YIELD name RETURN name',
        "RETURN apoc.cypher.runFirstColumnMany('RETURN 1', {}) AS r",
        "RETURN `apoc`.`cypher` . runFirstColumnSingle('RETURN 1', {}) AS r",
        "RETURN [1, 2][0..apoc.cypher.runFirstColumnSingle('RETURN 1', {})] AS r",
        "MATCH (n) WHERE n.x = apoc.cypher.runFirstColumnSingle('RETURN 1', {}) RETURN n",
    ],
)
def test_check_read_cypher_refuses(cypher, engine):
    """APOC writes, unlisted or unreadable procedure names, admin commands, USE and PROFILE are refused."""
    assert check_read_cypher(cypher, engine) is not None


@pytest.mark.parametrize('engine', _ENGINES)
@pytest.mark.parametrize(
    'cypher',
    [
        'EXPLAIN MATCH (n) RETURN n',
        'CYPHER runtime=slotted MATCH (n) RETURN n',
        '// why\nMATCH (n) RETURN n',
        'MATCH (n) CALL { WITH n MATCH (n)-->(m) RETURN m } RETURN m',
        'MATCH (n) CALL (n) { MATCH (n)-->(m) RETURN m } RETURN m',
        'MATCH (n) WHERE n.use = 1 OR n.union = 1 RETURN n',
        "RETURN 'CALL apoc.x()'",
        'MATCH (n) RETURN n UNION ALL MATCH (n) RETURN n',
        'MATCH (call:Call {id: 1})-[:KNOWS|CALL]->(m) WHERE m:Call RETURN call',
        'UNWIND [1, 2] AS call RETURN call',
        'MATCH (n:!Call) WHERE n.x IS :: INTEGER! RETURN n',
        "RETURN apoc.text.join(['a'], ',') AS r, 'apoc.cypher.run()' AS s",
        r"RETURN 'Caf\u00e9'",
    ],
)
def test_check_read_cypher_passes_reads(cypher, engine):
    """Prefixes, read subqueries and keywords that are only data or property names pass on every engine."""
    assert check_read_cypher(cypher, engine) is None


@pytest.mark.parametrize('engine', ['neo4j', 'falkordb'])
@pytest.mark.parametrize('cypher', ['CALL db.labels()', 'CALL `db`.`labels`()'])
def test_listed_procedures_pass_on_neo4j_and_falkordb(cypher, engine):
    """A listed procedure passes, plain or back-quoted part by part."""
    assert check_read_cypher(cypher, engine) is None


def test_age_lists_no_procedures():
    """AGE has no allow-list, so even a schema procedure is refused there."""
    assert check_read_cypher('CALL db.labels()', 'age') is not None


@pytest.mark.parametrize('engine', ['neo4j', 'falkordb'])
def test_extra_read_procedures_are_exact_names(engine):
    """An operator-listed name passes; a wildcard entry admits nothing."""
    assert check_read_cypher("CALL gds.pageRank.stream('g')", engine, ['gds.pageRank.stream']) is None
    assert check_read_cypher(f'CALL apoc.cypher.runWrite({_WRITE})', engine, ['apoc.*']) is not None
