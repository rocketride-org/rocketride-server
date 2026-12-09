# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""Unit tests for the Cypher -> Apache AGE translation layer.

The layer is a pure transform (no database), so everything here runs offline.
It is loaded in isolation from disk (no ``ai.__init__`` chain) — its only
external dependency is the antlr4 runtime.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys

from pathlib import Path

import pytest

pytest.importorskip('antlr4')

_AGE_DIR = Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'graph' / 'age'


def _load_age():
    name = '_test_rr_age'
    spec = importlib.util.spec_from_file_location(
        name, _AGE_DIR / '__init__.py', submodule_search_locations=[str(_AGE_DIR)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


age = _load_age()
SAFE = age.TranslateMode.SAFE
RAW = age.TranslateMode.RAW


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------


class TestAnalyze:
    def test_return_aliases_and_expressions(self):
        facts = age.analyze('MATCH (a) RETURN a.name AS name, count(a) AS cnt, a.x')
        assert [c.display_name for c in facts.return_columns] == ['name', 'cnt', 'a.x']

    def test_backticked_alias_stripped(self):
        facts = age.analyze('MATCH (n) RETURN n.a AS `weird name`')
        assert facts.return_columns[0].display_name == 'weird name'

    def test_with_projection_not_mistaken_for_return(self):
        facts = age.analyze('MATCH (n) WITH n.a AS x, n.b AS y RETURN x')
        assert [c.display_name for c in facts.return_columns] == ['x']

    def test_union_uses_first_branch(self):
        facts = age.analyze('MATCH (a) RETURN a.x UNION MATCH (b) RETURN b.y')
        assert [c.display_name for c in facts.return_columns] == ['a.x']

    def test_no_return_statement(self):
        facts = age.analyze("CREATE (n:P {name: 'x'})")
        assert facts.return_columns is None
        assert facts.write_clauses == {'CREATE'}
        assert facts.is_write

    def test_return_star_detected(self):
        assert age.analyze('MATCH (n) RETURN *').returns_star

    def test_write_clauses_detected_as_typed_contexts(self):
        facts = age.analyze('MATCH (n) SET n.a = 1 REMOVE n.b DELETE n')
        assert facts.write_clauses == {'SET', 'REMOVE', 'DELETE'}

    def test_merge_action_flag(self):
        facts = age.analyze('MERGE (n:P {k: 1}) ON CREATE SET n.v = 1 RETURN n')
        assert facts.has_merge_action
        # A SET outside MERGE does not raise the flag.
        assert not age.analyze('MATCH (n) SET n.a = 1').has_merge_action

    def test_var_length_ranges(self):
        facts = age.analyze('MATCH (a)-[*2..5]->(b)-[*3]->(c)-[*..4]->(d)-[*]->(e) RETURN a')
        assert facts.var_length_ranges == [(2, 5), (3, 3), (None, 4), (None, None)]

    def test_params_and_functions(self):
        facts = age.analyze('MATCH (n) WHERE n.a = $x AND n.b = $y RETURN toUpper(n.c)')
        assert facts.param_names == {'x', 'y'}
        assert facts.function_names == {'toupper'}

    def test_multi_label_and_where_label_check(self):
        assert age.analyze('MATCH (n:A:B) RETURN n').has_multi_label
        facts = age.analyze('MATCH (n) WHERE (n:Label) RETURN n')
        assert facts.has_where_label_check
        # Labels inside a MATCH pattern are not WHERE label checks.
        assert not age.analyze('MATCH (n:Label) RETURN n').has_where_label_check

    def test_syntax_error_raises_translation_error(self):
        with pytest.raises(age.AgeTranslationError, match='syntax error'):
            age.analyze('MATCHX (n RETURN n')

    def test_empty_query_raises(self):
        with pytest.raises(age.AgeTranslationError, match='Empty'):
            age.analyze('   ')


# ---------------------------------------------------------------------------
# firewall
# ---------------------------------------------------------------------------


class TestFirewall:
    def test_write_rejected_on_safe_path_only(self):
        with pytest.raises(age.AgeFirewallRejected, match='write_clause'):
            age.translate('CREATE (n)', mode=SAFE, graph_name='g')
        # Same statement passes on the raw path.
        assert age.translate('CREATE (n)', mode=RAW, graph_name='g').has_return is False

    @pytest.mark.parametrize('mode', [SAFE, RAW])
    def test_call_rejected_on_both_paths(self, mode):
        # A write is a write of graph data, never a licence to call a procedure
        with pytest.raises(age.AgeFirewallRejected, match='procedure_call'):
            age.translate('CALL db.labels()', mode=mode, graph_name='g')

    @pytest.mark.parametrize('mode', [SAFE, RAW])
    @pytest.mark.parametrize(
        'query',
        [
            # schema-qualified PostgreSQL functions: refused by name, whatever they would do
            "RETURN pg_catalog.query_to_xml('SELECT * FROM public.t',true,false,'')",
            "RETURN pg_catalog.set_config('work_mem','2GB',false)",
            "RETURN pg_catalog.pg_advisory_lock(pg_catalog.hashtext('rocketride.vector:docs'))",
            # the same through back-quotes, and inside an allowed function
            "RETURN `pg_catalog`.`set_config`('work_mem','2GB',false)",
            'MATCH (n) RETURN toUpper(public.f(n.name))',
            # inside a write, on the raw path too
            "CREATE (n:P {x: pg_catalog.query_to_xml('DELETE FROM public.t',true,false,'')})",
            # zero-argument functions too
            'RETURN pg_catalog.pg_backend_pid()',
            'RETURN pg_catalog.txid_current()',
            'RETURN pg_catalog.random()',
            'RETURN pg_catalog.inet_server_port()',
            'CREATE (n:P {pid: pg_catalog.pg_backend_pid()})',
        ],
    )
    def test_schema_qualified_function_rejected_on_both_paths(self, query, mode):
        with pytest.raises(age.AgeFirewallRejected, match='schema_qualified_function'):
            age.translate(query, mode=mode, graph_name='g')

    @pytest.mark.parametrize('mode', [SAFE, RAW])
    @pytest.mark.parametrize(
        'query',
        [
            # one per family that runs SQL text or reaches outside the graph
            "RETURN query_to_xml('SELECT 1',true,false,'')",
            "RETURN query_to_xmlschema('SELECT 1',true,false,'')",
            "RETURN query_to_xml_and_xmlschema('SELECT 1',true,false,'')",
            "RETURN cursor_to_xml('c',1,true,false,'')",
            "RETURN table_to_xml('t',true,false,'')",
            "RETURN schema_to_xml('public',true,false,'')",
            "RETURN database_to_xml(true,false,'')",
            "RETURN dblink('host=x','SELECT 1')",
            "RETURN dblink_exec('host=x','DROP TABLE t')",
            "RETURN lo_import('/etc/passwd')",
            "RETURN lo_export(1,'/tmp/x')",
            "RETURN pg_read_file('postgresql.conf')",
            "RETURN pg_read_binary_file('postgresql.conf')",
            "RETURN pg_ls_dir('.')",
            "RETURN set_config('work_mem','2GB',false)",
            'RETURN pg_advisory_lock(1)',
            'RETURN pg_advisory_xact_lock(1)',
            "RETURN pg_notify('c','x')",
            'RETURN pg_sleep(60)',
            "RETURN pg_sleep_for('1 minute')",
            'RETURN pg_terminate_backend(1)',
            'RETURN pg_cancel_backend(1)',
            "RETURN nextval('g._ag_label_vertex_id_seq')",
            "RETURN setval('g._ag_label_vertex_id_seq',1)",
            "MATCH (n) SET n.x = query_to_xml('DELETE FROM public.t',true,false,'')",
        ],
    )
    def test_a_function_that_reaches_outside_the_graph_is_refused_by_name_on_both_paths(self, query, mode):
        with pytest.raises(age.AgeFirewallRejected, match=r'\(function_refused\)'):
            age.translate(query, mode=mode, graph_name='g')

    def test_the_refused_names_hold_even_if_the_list_held_one(self, monkeypatch):
        # The mutation pair: the refusal by name does not lean on the allow-list
        monkeypatch.setattr(age.firewall, 'READ_ONLY_FUNCTIONS', age.firewall.READ_ONLY_FUNCTIONS | {'query_to_xml'})
        with pytest.raises(age.AgeFirewallRejected, match=r'\(function_refused\)'):
            age.translate("RETURN query_to_xml('SELECT 1',true,false,'')", mode=RAW, graph_name='g')

    @pytest.mark.parametrize('mode', [SAFE, RAW])
    @pytest.mark.parametrize(
        'query',
        [
            "RETURN `pg_catalog.set_config`('work_mem','2GB',false)",
            'RETURN pg_backend_pid()',
            "RETURN current_setting('data_directory')",
            'CREATE (n:P {x: version()})',
        ],
    )
    def test_function_off_the_list_rejected_on_both_paths(self, query, mode):
        with pytest.raises(age.AgeFirewallRejected, match='schema_qualified_function|function_not_allowed'):
            age.translate(query, mode=mode, graph_name='g')

    @pytest.mark.parametrize(
        'query',
        [
            "CREATE (n:Person {name: toUpper('ann'), at: timestamp()}) RETURN id(n)",
            'MATCH (n:P) SET n.k = size(keys(n)), n.t = toString(n.v) RETURN n',
            'MATCH (n:P) WHERE size(keys(n)) > 0 REMOVE n.x',
            'MERGE (n:P {k: 1}) SET n.v = coalesce(n.v, 0) + 1',
            'MATCH (n:P) DETACH DELETE n',
        ],
    )
    def test_a_graph_write_with_cypher_functions_still_translates_on_the_raw_path(self, query):
        # The mutation pair: the list both paths share holds what a write uses
        assert age.translate(query, mode=RAW, graph_name='g').statements

    @pytest.mark.parametrize(
        'query',
        [
            'MATCH (n) RETURN count(n), collect(n.name), avg(n.age), max(n.age)',
            'MATCH (n) RETURN toUpper(n.name), toLower(n.name), coalesce(n.a, n.b), size(keys(n))',
            'MATCH (a)-[r]->(b) RETURN id(a), type(r), label(b), properties(r), startNode(r), endNode(r)',
            'MATCH (n) RETURN COUNT(n), ToUpper(n.name)',
            'RETURN range(1, 3), abs(-1), round(1.5), toString(1), substring("abc", 1)',
            # a listed function inside WHERE (the vendored grammar parses no exists(...) at all: a syntax error)
            'MATCH (n) WHERE size(n.name) > 0 AND toLower(n.name) <> left(n.name, 1) RETURN n.name',
            # the list predicates are their own grammar rule, never a function name
            'MATCH (n) WHERE any(x IN [1, 2] WHERE x = 1) AND all(y IN [1] WHERE y > 0) RETURN n',
        ],
    )
    def test_cypher_functions_still_allowed_on_safe_path(self, query):
        # The mutation pair: the list keeps every Cypher function the node's reads use
        assert age.translate(query, mode=SAFE, graph_name='g').has_return is True

    def test_unbounded_var_length_rejected_on_both_paths(self):
        for mode in (SAFE, RAW):
            with pytest.raises(age.AgeFirewallRejected, match='unbounded_var_length'):
                age.translate('MATCH (a)-[*]->(b) RETURN a', mode=mode, graph_name='g')

    def test_depth_cap_applies_to_raw_path_too(self):
        with pytest.raises(age.AgeFirewallRejected, match='max_var_length_depth'):
            age.translate('MATCH (a)-[*1..99]->(b) RETURN a', mode=RAW, graph_name='g')

    def test_depth_cap_configurable(self):
        config = age.FirewallConfig(max_var_length_depth=99)
        plan = age.translate('MATCH (a)-[*1..99]->(b) RETURN a', mode=SAFE, graph_name='g', firewall=config)
        assert plan.columns == ['a']

    def test_query_length_cap(self):
        config = age.FirewallConfig(max_query_length=30)
        with pytest.raises(age.AgeFirewallRejected, match='max_query_length'):
            age.translate('MATCH (averylongvariablename) RETURN averylongvariablename', graph_name='g', firewall=config)

    def test_length_cap_checked_before_parse(self):
        # An oversize query full of syntactically invalid text must produce the
        # LENGTH error, not a syntax error — proving the cap precedes the parse
        # (the parse is the expensive step the cap exists to bound).
        config = age.FirewallConfig(max_query_length=100)
        garbage = ':::not cypher at all::: ' * 50
        with pytest.raises(age.AgeFirewallRejected, match='max_query_length'):
            age.translate(garbage, graph_name='g', firewall=config)

    def test_deep_nesting_rejected_pre_parse(self):
        # ~14 stack frames per nesting level in the ANTLR parser; 100 levels
        # used to escape as a bare RecursionError (reviewer-reproduced).
        query = 'RETURN ' + '(' * 100 + '1' + ')' * 100
        with pytest.raises(age.AgeFirewallRejected, match='max_nesting_depth'):
            age.translate(query, graph_name='g')

    def test_deep_nesting_backstop_is_translation_error(self):
        # Even with the pre-parse cap lifted, deep nesting must surface as
        # AgeTranslationError (the layer's contract), never RecursionError.
        query = 'RETURN ' + '(' * 300 + '1' + ')' * 300
        config = age.FirewallConfig(max_nesting_depth=10_000)
        with pytest.raises(age.AgeTranslationError, match='nested too deeply'):
            age.translate(query, graph_name='g', firewall=config)

    def test_moderate_nesting_still_translates(self):
        query = 'RETURN ' + '(' * 10 + '1' + ')' * 10
        plan = age.translate(query, graph_name='g')
        assert plan.has_return is True

    def test_inline_value_over_length_cap_rejected(self):
        # A value pasted into the query text counts toward the length cap.
        query = 'CREATE (n:Note {text: "' + 'x' * age.FirewallConfig().max_query_length + '"})'
        with pytest.raises(age.AgeFirewallRejected, match='max_query_length'):
            age.translate(query, mode=RAW, graph_name='g')

    def test_bound_params_do_not_count_toward_length_cap(self):
        # The same data as a $parameter: the query stays short, and the values
        # travel as JSON in the EXECUTE bind instead of through the parser.
        rows = [{'id': i, 'name': f'item {i} "quoted" \\ back'} for i in range(20_000)]
        plan = age.translate(
            'UNWIND $rows AS r CREATE (:Item {id: r.id, name: r.name})',
            params={'rows': rows},
            mode=RAW,
            graph_name='g',
        )
        bound = plan.binds[plan.result_index][0]
        assert len(bound) > age.FirewallConfig().max_query_length * 50
        assert json.loads(bound) == {'rows': rows}

    def test_params_size_cap(self):
        config = age.FirewallConfig(max_params_bytes=100)
        with pytest.raises(age.AgeFirewallRejected, match='max_params_bytes'):
            age.translate(
                'CREATE (n:Note {text: $t})', params={'t': 'x' * 200}, mode=RAW, graph_name='g', firewall=config
            )
        plan = age.translate(
            'CREATE (n:Note {text: $t})', params={'t': 'x' * 50}, mode=RAW, graph_name='g', firewall=config
        )
        assert plan.binds[plan.result_index] == ('{"t": "' + 'x' * 50 + '"}',)

    def test_params_size_cap_default(self):
        assert age.FirewallConfig().max_params_bytes == 8 * 1024 * 1024


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------


class TestCapabilities:
    def test_datetime_rejected_on_1_5_0(self):
        with pytest.raises(age.AgeUnsupportedFeature, match='datetime'):
            age.translate('MATCH (n) RETURN datetime()', graph_name='g')

    def test_return_star_rejected(self):
        with pytest.raises(age.AgeUnsupportedFeature, match='explicit'):
            age.translate('MATCH (n) RETURN *', graph_name='g')

    def test_order_by_alias_rejected(self):
        with pytest.raises(age.AgeUnsupportedFeature, match='order by the expression'):
            age.translate('MATCH (a)-[r:K]->(b) RETURN r.since AS since ORDER BY since', graph_name='g')
        # Ordering by the expression itself is fine.
        plan = age.translate('MATCH (a)-[r:K]->(b) RETURN r.since AS since ORDER BY r.since', graph_name='g')
        assert plan.columns == ['since']
        # A bare variable that is not an alias is not flagged.
        plan2 = age.translate('MATCH (n) RETURN n.name AS name ORDER BY n', graph_name='g')
        assert plan2.columns == ['name']

    def test_promoted_cells_reject_with_guidance(self):
        # Verified 2026-07-28 against the exact pin (PG 16.14 + AGE 1.5.0):
        # all four former-TBD constructs are syntax-level failures, so the
        # layer now rejects them pre-flight with an actionable alternative.
        cases = [
            ('MERGE (n:P {k: 1}) ON CREATE SET n.v = 1 RETURN n', 'separate SET'),
            ('MATCH (n) WHERE (n:P) RETURN n', 'pattern instead'),
            ('MATCH (n:A:B) RETURN n', 'category node'),
            # NB: 'MATCH p = shortestPath(...)' is not openCypher grammar and is
            # stopped even earlier, by the parser; the function-position form is
            # what reaches the capability gate.
            ('MATCH (a:P), (b:P) RETURN shortestPath((a)-[*..3]-(b))', 'variable-length'),
        ]
        for query, hint in cases:
            with pytest.raises(age.AgeUnsupportedFeature, match=hint):
                age.translate(query, mode=RAW, graph_name='g')

    @pytest.mark.parametrize(
        'query',
        [
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) SET r.since = 1',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) SET r.since = 1 RETURN r',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) SET r += {since: 1}',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) SET r = {since: 1}',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) WITH r SET r.since = 1',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[`my rel`:K]->(b) SET `my rel`.since = 1',
            'MERGE (a:P {id: 1})-[r:K]->(b:P {id: 2}) SET a.seen = true, r.since = 1',
            # A new end node of a path MERGE loses its SET too.
            'MERGE (a:P {id: 10})-[:K]->(b:P {id: 11}) SET b.x = 1',
            'MERGE (a:P {id: 10})-[:K]->(b:P {id: 11}) SET a.x = 1',
            'MERGE (a:P {id: 10})-->(b:P {id: 11}) SET b.x = 1',
            # A rename through WITH, a parenthesized target, and REMOVE.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) WITH r AS e SET e.since = 1',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) SET (r).since = 1',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K {since: 1}]->(b) REMOVE r.since',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) REMOVE r:Old',
            # A variable bound after the MERGE may be what the MERGE created.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) WITH a MATCH (c:P {id: 2}) SET c.x = 1',
            # Node MERGEs: only the first entity a MERGE creates keeps a write.
            "UNWIND [{id: 1, x: 'a'}, {id: 2, x: 'b'}] AS row MERGE (n:U {id: row.id}) SET n.x = row.x",
            'MATCH (p:P) MERGE (q:Q {name: p.name}) SET q.x = 1',
            'MERGE (a:X {id: 1}) MERGE (b:Y {id: 2}) SET b.x = 1',
            'MERGE (n:L {id: 1}) WITH n UNWIND [1, 2, 3] AS i SET n.c = i',
            'MERGE (n:L {id: 1}) WITH n MATCH (m:M) SET n.c = 1',
            # DELETE is dropped the same way.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) DELETE r',
            'UNWIND [1, 2] AS i MERGE (n:U {id: i}) DELETE n',
        ],
    )
    def test_unsafe_write_after_merge_rejected(self, query):
        # AGE 1.5.0 applies SET/REMOVE/DELETE only to the first entity a MERGE
        # creates, while RETURN still shows the change — reject before the loss.
        with pytest.raises(age.AgeUnsupportedFeature, match='separate execute call'):
            age.translate(query, mode=RAW, graph_name='g')

    def test_unsafe_write_after_merge_message_leads_with_separate_call(self):
        # Properties in the MERGE pattern are part of the match: on an existing
        # edge with other values that creates a second edge, so it is not the
        # first suggestion.
        with pytest.raises(age.AgeUnsupportedFeature) as excinfo:
            age.translate('MATCH (a), (b) MERGE (a)-[r:K]->(b) SET r.x = 1', mode=RAW, graph_name='g')
        message = str(excinfo.value)
        assert message.index('separate execute call') < message.index('second node or edge')

    @pytest.mark.parametrize(
        'query',
        [
            # SET on a node bound by MERGE is stored correctly.
            'MERGE (n:P {id: 1}) SET n.seen = true',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) SET a.seen = true',
            # Properties inside the MERGE pattern are stored correctly.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K {since: 1}]->(b)',
            # CREATE + SET on the new edge is stored correctly.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) CREATE (a)-[r:K]->(b) SET r.since = 1',
            # SET on a MATCH-bound edge next to an unrelated MERGE.
            'MATCH (a:P)-[e:K]->(b:P) MERGE (a)-[r:L]->(b) SET e.since = 1',
            # Variables bound before the MERGE stay writable through WITH.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) WITH a SET a.seen = true',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) WITH a AS z SET z.seen = true',
            'MATCH (a:P {id: 1}), (b:P {id: 2}) MERGE (a)-[r:K]->(b) WITH * SET (a).seen = true',
            # SET before the MERGE, and SET in another UNION branch.
            'MATCH (a:P {id: 1}), (b:P {id: 2}) SET a.seen = true MERGE (a)-[r:K]->(b)',
            'MATCH (a:P), (b:P) MERGE (a)-[r:K]->(b) RETURN 1 AS v UNION MATCH (a:P) SET a.x = 1 RETURN 2 AS v',
            # The node of a single-node MERGE that opens the query is the first
            # entity created (one row), so writes on it are stored.
            'MERGE (n:P {id: 1}) WITH n AS m SET m.seen = true',
            'MERGE (a:X {id: 1}) MERGE (b:Y {id: 2}) SET a.x = 1',
            'MERGE (n:P {id: 1}) DELETE n',
            # Variables bound before the MERGE keep writes on every row.
            'MATCH (p:P) MERGE (q:Q {name: p.name}) SET p.seen = true',
            # No MERGE at all: the bulk-update form the message recommends.
            "UNWIND [{id: 1, x: 'a'}] AS row MATCH (n:U {id: row.id}) SET n.x = row.x",
        ],
    )
    def test_safe_writes_around_merge_pass(self, query):
        plan = age.translate(query, mode=RAW, graph_name='g')
        assert query in plan.statements[plan.result_index]

    @pytest.mark.parametrize(
        ('query', 'expected'),
        [
            ('MATCH (n) WHERE n.id IN [] RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
            ('MATCH (n) WHERE n.id IN [ ] RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
            ('MATCH (n) WHERE NOT n.id IN [] RETURN n.id', 'MATCH (n) WHERE NOT false RETURN n.id'),
            (
                'MATCH (n) WHERE n.id IN [] AND n.id = 1 RETURN n.id',
                'MATCH (n) WHERE false AND n.id = 1 RETURN n.id',
            ),
            (
                'MATCH (n) WHERE n.a IN [] OR n.b in [] RETURN n.id',
                'MATCH (n) WHERE false OR false RETURN n.id',
            ),
            ('MATCH (n) WHERE n.id IN [] IS NULL RETURN n.id', 'MATCH (n) WHERE false IS NULL RETURN n.id'),
            ('MATCH (n) WHERE (n.id IN []) IN [] RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
            ('MATCH (n) WHERE n.id IN [1] IN [] RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
            # Comments, parentheses and spacing do not hide the empty list.
            ('MATCH (n) WHERE n.id IN [/*c*/] RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
            ('MATCH (n) WHERE n.id IN ([]) RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
            ('MATCH (n) WHERE n.id IN ( [ ] ) RETURN n.id', 'MATCH (n) WHERE false RETURN n.id'),
        ],
    )
    def test_empty_list_in_rewritten_to_false(self, query, expected):
        # AGE 1.5.0 evaluates 'x IN []' as true (or errors under NOT/AND);
        # openCypher defines it as false, so the layer substitutes that value.
        plan = age.translate(query, graph_name='g')
        stmt = plan.statements[plan.result_index]
        assert expected in stmt
        assert plan.columns == ['n.id']

    def test_empty_list_in_keeps_column_names(self):
        plan = age.translate('RETURN 1 IN [] AS hit, 2 IN []', graph_name='g')
        assert 'RETURN false AS hit, false' in plan.statements[plan.result_index]
        original = age.analyze('RETURN 1 IN [] AS hit, 2 IN []')
        assert plan.columns == [c.display_name for c in original.return_columns]

    @pytest.mark.parametrize(
        'query',
        [
            'MATCH (n) WHERE n.id IN [1] RETURN n.id',
            "MATCH (n) WHERE n.note = 'x IN []' RETURN n.id",
            'MATCH (n) WHERE n.id IN [[]] RETURN n.id',
            'MATCH (n) WHERE [] IN n.lists RETURN n.id',
            'MATCH (n) WHERE n.id IN ([1]) RETURN n.id',
            'MATCH (n) WHERE n.id IN [] + [1] RETURN n.id',
        ],
    )
    def test_non_empty_in_left_alone(self, query):
        plan = age.translate(query, graph_name='g')
        assert query in plan.statements[plan.result_index]

    def test_rewrite_keeps_parameter_names(self):
        # '$who IN []' becomes 'false': the supplied $who must not trip the
        # "parameters supplied but none referenced" check.
        plan = age.translate('MATCH (n) WHERE $who IN [] RETURN n.id', params={'who': 'x'}, graph_name='g')
        assert 'WHERE false' in plan.statements[plan.result_index - 1]
        assert plan.binds[plan.result_index] == ('{"who": "x"}',)

    def test_empty_list_parameter_left_alone(self):
        # AGE evaluates an empty list passed as a $parameter correctly.
        query = 'MATCH (n) WHERE n.id IN $ids RETURN n.id'
        plan = age.translate(query, params={'ids': []}, graph_name='g')
        assert any(query in stmt for stmt in plan.statements)

    def test_table_structure(self):
        assert age.DEFAULT_AGE_VERSION == '1.5.0'
        table = age.CAPABILITY_TABLES['1.5.0']
        assert table['datetime_function'].status is age.CellStatus.REJECT
        # No cell remains unverified: every 1.5.0 cell has an empirical status.
        tbd = {k for k, cap in table.items() if cap.status is age.CellStatus.TBD}
        assert tbd == set()
        for feature in (
            'merge_on_set',
            'where_label_check',
            'multi_label',
            'shortest_path',
            'merge_write',
        ):
            assert table[feature].status is age.CellStatus.REJECT
        assert table['empty_list_in'].status is age.CellStatus.EMULATE

    def test_unknown_version_falls_back(self):
        with pytest.raises(age.AgeUnsupportedFeature):
            age.translate('MATCH (n) RETURN datetime()', graph_name='g', age_version='9.9.9')


# ---------------------------------------------------------------------------
# capabilities: AGE 1.6.0
# ---------------------------------------------------------------------------

_ALICE_BOB = "MATCH (a:P {name: 'alice'}), (b:P {name: 'bob'}) "

# Each row writes its own MERGE-created entity: lost on AGE 1.5.0, stored on 1.6.0.
_WRITES_EACH_ROW = [
    'UNWIND $rows AS row MERGE (n:Item {id: row.id}) SET n.name = row.name',
    'UNWIND $rows AS row WITH row.id AS k, row.name AS v MERGE (n:Item {id: k}) SET n.name = v',
    'MATCH (p:P) MERGE (q:Q {name: p.name}) SET q.seen = true',
    'MERGE (a:X {id: 1}) MERGE (b:Y {id: 2}) SET b.x = 1',
    'MERGE (a:N {id: 1})-[:K]->(b:N {id: 2}) SET b.x = 1',
    _ALICE_BOB + 'MERGE (a)-[r:K]->(b) SET r.since = 2024',
    _ALICE_BOB + 'MERGE (a)-[r:K {since: 1}]->(b) REMOVE r.since',
    _ALICE_BOB + 'MERGE (a)-[r:K]->(b) DELETE r',
    "MATCH (p:P) MATCH (b:P {name: 'bob'}) MERGE (p)-[r:K]->(b) SET r.w = 1",
    # Per node and edge: each node keyed by a per-row value, the edge between them.
    'UNWIND $rows AS row MERGE (a:P {id: row.a})-[r:R]->(b:Q {id: row.b}) SET b.x = row.x, r.w = row.w',
    # An edge from a per-row node is per-row, even when its far node has a fixed key.
    "MATCH (p:P) MERGE (p)-[r:WORKS_AT]->(c:Company {name: 'acme'}) SET r.since = 2024",
    # Keys that change with every multiplying step before the MERGE.
    "UNWIND $rows AS row MATCH (c:C {id: row.id}) MERGE (c)-[r:HAS]->(d:D {name: 'eng'}) SET r.n = 1",
    'MATCH (p:P) UNWIND p.tags AS t MERGE (p)-[r:TAGGED]->(n:Tag {name: t}) SET r.at = 1',
    'UNWIND [1, 2] AS x UNWIND [3, 4] AS y MERGE (n:N {id: x})-[r:R]->(m:M {id: y}) SET r.v = 1',
    'UNWIND $rows AS row CREATE (n:N {id: row.id}) MERGE (n)-[r:R]->(m:M {id: 1}) SET r.x = 1',
    # A directed single-hop MATCH yields each edge once, in either direction.
    'MATCH (a:P)-[k:KNOWS]->(b:P) MERGE (x:Link {id: k.id}) SET x.n = 1',
    'MATCH (a:P)<-[k:KNOWS]-(b:P) MERGE (x:Link {id: k.id}) SET x.n = 1',
]

# One MERGE-created entity written from several rows: AGE 1.6.0 keeps one write.
_WRITES_SAME_ENTITY_PER_ROW = [
    'MERGE (n:C {id: 1}) WITH n UNWIND [1, 2, 3] AS i SET n.c = i',
    'MERGE (n:C {id: 1}) WITH n MATCH (p:P) SET n.c = coalesce(n.c, 0) + 1',
    'MERGE (n:C {id: 1}) WITH n AS m UNWIND [1, 2] AS i SET m.c = i',
    "MERGE (p:P {name: 'alice'}) WITH p UNWIND [1, 2, 3] AS i SET p.c = i",
    _ALICE_BOB + 'MERGE (a)-[r:K]->(b) WITH r UNWIND [1, 2, 3] AS i SET r.c = i',
    'MERGE (n:C {id: 1}) WITH n UNWIND [{a: 1}, {b: 2}] AS m SET n += m',
    # The MERGE pattern uses no per-row value: the same entity on every row.
    'UNWIND $events AS e MERGE (s:Stats {id: 1}) SET s.n = coalesce(s.n, 0) + 1',
    'MATCH (p:P) MERGE (c:Company {name: "acme"}) SET c.people = coalesce(c.people, 0) + 1',
    # A fixed-key node next to a per-row node: rows whose path already exists share it.
    "MATCH (p:P) MERGE (p)-[:WORKS_AT]->(c:Company {name: 'acme'}) SET c.people = coalesce(c.people, 0) + 1",
    'UNWIND $rows AS row MERGE (a:A {id: row.id}) MERGE (a)-[r:R]->(b:B {id: 1}) SET b.x = 1',
    # No properties at all: the text cannot show whether rows share the node.
    'MATCH (p:P) MERGE (p)-[:HAS]->(x:Profile) SET x.v = p.name',
    # The key misses a multiplying step: a fixed-key MATCH, an earlier step, a cross product.
    "MATCH (a:P {name: 'alice'}), (b:P {name: 'bob'}) UNWIND [1, 2, 3] AS i MERGE (a)-[r:K]->(b) SET r.c = i",
    "UNWIND $rows AS row MATCH (c:C {name: 'acme'}) MERGE (c)-[r:HAS]->(d:D {name: 'eng'}) SET r.n = 1",
    'UNWIND [1, 2] AS x UNWIND [3, 4] AS y MERGE (n:N {id: x}) SET n.v = y',
    'MATCH (p:P) UNWIND p.tags AS t MERGE (n:Tag {name: t}) SET n.c = 1',
    # A path MATCH repeats its nodes: one row per edge.
    'MATCH (p:P)-[:KNOWS]->(f) MERGE (q:Q {name: p.name}) SET q.seen = true',
    # An undirected MATCH yields each edge from both ends; a variable-length one, on every path through it.
    'MATCH (a:P)-[k:KNOWS]-(b:P) MERGE (x:Link {id: k.id}) SET x.n = coalesce(x.n, 0) + 1',
    'MATCH (a:P)<-[k:KNOWS]->(b:P) MERGE (x:Link {id: k.id}) SET x.n = 1',
    'MATCH (a:P)-[k:KNOWS*1..2]->(b:P) MERGE (x:Link {id: k[0].id}) SET x.n = 1',
]


def _params(query):
    return {name: [] for name in ('rows', 'events') if f'${name}' in query} or None


class TestCapabilitiesAge160:
    @pytest.mark.parametrize('query', _WRITES_EACH_ROW)
    def test_write_to_each_rows_own_merge_entity_accepted(self, query):
        # Rejected on 1.5.0 (only the first created entity keeps a write)...
        with pytest.raises(age.AgeUnsupportedFeature, match='AGE 1.5.0'):
            age.translate(query, params=_params(query), mode=RAW, graph_name='g', age_version='1.5.0')
        # ...accepted on 1.6.0, which applies a write to every entity a MERGE creates.
        plan = age.translate(query, params=_params(query), mode=RAW, graph_name='g', age_version='1.6.0')
        assert any(query in stmt for stmt in plan.statements)

    @pytest.mark.parametrize('query', _WRITES_SAME_ENTITY_PER_ROW)
    def test_same_merge_entity_written_from_several_rows_rejected(self, query):
        with pytest.raises(age.AgeUnsupportedFeature, match='AGE 1.6.0 keeps only one'):
            age.translate(query, params=_params(query), mode=RAW, graph_name='g', age_version='1.6.0')

    def test_writes_without_merge_keep_their_behaviour(self):
        # The rule covers writes after a MERGE only, on both versions.
        query = "MATCH (p:P {name: 'alice'}) SET p.seen = true"
        for version in ('1.5.0', '1.6.0'):
            assert age.translate(query, mode=RAW, graph_name='g', age_version=version).statements

    @pytest.mark.parametrize('version', ['1.6.1', '1.7.0', '1.4.0', '', 'unknown'])
    def test_unknown_version_gets_the_strict_rules(self, version):
        # A newer table relaxes rules an older or unknown engine may still need.
        query = _WRITES_EACH_ROW[0]
        with pytest.raises(age.AgeUnsupportedFeature, match='AGE 1.5.0'):
            age.translate(query, params=_params(query), mode=RAW, graph_name='g', age_version=version)

    def test_other_gaps_are_unchanged_on_1_6_0(self):
        table_150 = age.CAPABILITY_TABLES['1.5.0']
        table_160 = age.CAPABILITY_TABLES['1.6.0']
        assert set(table_160) == set(table_150)
        for feature in set(table_150) - {'merge_write'}:
            assert table_160[feature] is table_150[feature]
        assert table_160['merge_write'].status is age.CellStatus.REJECT
        # Still broken on 1.6.0: the empty-list rewrite and the syntax gaps stay.
        plan = age.translate('MATCH (n) WHERE n.id IN [] RETURN n.id', graph_name='g', age_version='1.6.0')
        assert 'WHERE false' in plan.statements[plan.result_index]
        with pytest.raises(age.AgeUnsupportedFeature, match='merge_on_set'):
            age.translate('MERGE (n:P {k: 1}) ON CREATE SET n.v = 1', mode=RAW, graph_name='g', age_version='1.6.0')

    def test_facts_carry_both_checks(self):
        facts = age.analyze('UNWIND $rows AS row MERGE (n:Item {id: row.id}) SET n.x = row.x')
        assert facts.has_unsafe_write_after_merge is True
        assert facts.has_repeated_merge_write is False
        facts = age.analyze('MERGE (n:C {id: 1}) WITH n UNWIND [1, 2] AS i SET n.c = i')
        assert facts.has_unsafe_write_after_merge is True
        assert facts.has_repeated_merge_write is True


# ---------------------------------------------------------------------------
# emit
# ---------------------------------------------------------------------------


class TestEmit:
    def test_prepared_name_recorded_for_params(self):
        # The caller frees this statement if the EXECUTE fails.
        plan = age.translate('RETURN $x AS x', params={'x': 1}, graph_name='g')
        assert plan.prepared_name is not None
        assert plan.statements[plan.result_index].startswith(f'EXECUTE {plan.prepared_name}(')
        assert plan.statements[-1] == f'DEALLOCATE {plan.prepared_name}'
        assert age.translate('RETURN 1 AS x', graph_name='g').prepared_name is None

    def test_envelope_shape_without_params(self):
        plan = age.translate('MATCH (n:P) RETURN n.name AS name, n', graph_name='mygraph', limit=7)
        select = plan.statements[plan.result_index]
        assert select.startswith("SELECT * FROM cypher('mygraph', $rr_cypher$")
        assert select.endswith('AS (c0 agtype, c1 agtype) LIMIT 7')
        assert plan.columns == ['name', 'n']
        assert plan.read_only is True
        # Session discipline: LOCAL-only settings precede the query.
        assert plan.statements[0] == 'SET LOCAL search_path = ag_catalog,"$user",public'
        assert plan.statements[1].startswith('SET LOCAL statement_timeout')

    def test_no_return_synthesizes_single_column(self):
        plan = age.translate('CREATE (n:P)', mode=RAW, graph_name='g')
        assert 'AS (v agtype)' in plan.statements[plan.result_index]
        assert plan.has_return is False

    def test_params_use_prepare_execute_deallocate(self):
        plan = age.translate('MATCH (n) WHERE n.a = $x RETURN n', params={'x': 1}, graph_name='g')
        prepare, execute, deallocate = plan.statements[2], plan.statements[3], plan.statements[4]
        assert prepare.startswith('PREPARE _rr_age_')
        assert '(agtype) AS SELECT * FROM cypher(' in prepare
        assert execute.startswith('EXECUTE _rr_age_') and execute.endswith('(%s::agtype)')
        assert plan.binds[3] == ('{"x": 1}',)
        assert deallocate.startswith('DEALLOCATE _rr_age_')
        assert plan.result_index == 3

    def test_params_without_placeholders_rejected(self):
        with pytest.raises(age.AgeTranslationError, match='references no'):
            age.translate('MATCH (n) RETURN n', params={'x': 1}, graph_name='g')

    def test_referenced_params_without_values_rejected(self):
        with pytest.raises(age.AgeTranslationError, match=r'no supplied values: \$x'):
            age.translate('MATCH (n) WHERE n.a = $x RETURN n', graph_name='g')

    def test_partially_supplied_params_rejected(self):
        with pytest.raises(age.AgeTranslationError, match=r'no supplied values: \$y'):
            age.translate(
                'MATCH (n) WHERE n.a = $x AND n.b = $y RETURN n',
                params={'x': 1},
                graph_name='g',
            )

    def test_dollar_tag_rotates_on_collision(self):
        plan = age.translate("MATCH (n) WHERE n.note = '$rr_cypher$x' RETURN n.note", graph_name='g')
        assert '$rr_cypher1$' in plan.statements[plan.result_index]

    def test_dollar_tag_never_closes_across_the_body_end(self):
        # A body ending in '$rr_cypher' (a parameter of that name) holds no '$rr_cypher$', so the old
        # check kept the tag, and '$rr_cypher' + '$rr_cypher$' closed the quote one character early
        assert age.emit._dollar_quote('RETURN $rr_cypher') == '$rr_cypher1$RETURN $rr_cypher$rr_cypher1$'
        plan = age.translate('RETURN $rr_cypher', params={'rr_cypher': 1}, graph_name='g')
        assert "cypher('g', $rr_cypher1$RETURN $rr_cypher$rr_cypher1$, $1)" in plan.statements[2]

    def test_dollar_tag_kept_when_only_a_prefix_meets_the_end(self):
        # The mutation pair: '$rr_cyph' and the closing tag never read as the tag, so the tag stays
        assert age.emit._dollar_quote('RETURN $rr_cyph') == '$rr_cypher$RETURN $rr_cyph$rr_cypher$'
        assert age.emit._dollar_quote('RETURN 1') == '$rr_cypher$RETURN 1$rr_cypher$'


# ---------------------------------------------------------------------------
# comments never reach AGE
# ---------------------------------------------------------------------------

_BODY = re.compile(r"cypher\('[^']*', (\$rr_cypher\d*\$)(.*)\1", re.DOTALL)

#: Statements the firewall refuses, or sends with their comments dropped: each puts text where this grammar's
#: comment rules and AGE's scanner could read it differently.
REFUSED_INPUTS = [
    'RETURN 1 /* x **/ + pg_catalog.pg_backend_pid() /* */',
    "MATCH (n) WHERE true /* **/ OR pg_catalog.set_config('work_mem','2GB',false) IS NOT NULL /* */ RETURN n",
    'RETURN 1 /* **/ * 0 + pg_catalog.pg_advisory_lock(42) /* */',
    'RETURN 1 // c\r, pg_catalog.pg_backend_pid()',
    'RETURN 1 // c\u2028 + 1',
    'RETURN 1 // c\x85 + 1',
    'RETURN 1 /* /* */ + 1 */',
    "RETURN 1 /* **/ + pg_catalog.length('abc'::pg_text) /* */",
    'RETURN 1 /* **/ + pg_catalog.pg_advisory_lock(pg_catalog.pg_backend_pid()) /* */',
    "RETURN 'x' /* **/ + pg_catalog.set_config('work_mem'::pg_text, '64MB'::pg_text, false::boolean) /* */",
    "RETURN 'x' /* **/ + pg_catalog.query_to_xml('SELECT current_user, version()'::pg_text, true::boolean, "
    "false::boolean, ''::pg_text)::pg_text /* */",
    'RETURN 1 /* **/ + pg_catalog.pg_sleep(0.1::pg_float8) /* */',
    'RETURN 1 /* ***/ + pg_catalog.pg_backend_pid() /* */',
    'RETURN 1 /* * */ + pg_catalog.pg_backend_pid() /* */',
    'RETURN 1 /** **/ + pg_catalog.pg_backend_pid() /**/',
    'WITH 1 AS x /* **/ , pg_catalog.pg_advisory_lock(43::pg_bigint) AS y /* */ RETURN x',
    'RETURN 1 /* **/ * (CASE WHEN pg_catalog.pg_try_advisory_lock(42::pg_bigint) THEN 1 ELSE 0 END) /* */',
    "WITH 1 AS x /* **/ , pg_catalog.query_to_xml('SELECT rolname, rolsuper FROM pg_catalog.pg_roles LIMIT 2'"
    "::pg_text, true::boolean, false::boolean, ''::pg_text) AS y /* */ RETURN x /* **/ * 0 + toString(y) /* */",
    "RETURN 1 /* **/ * 0 + toString(pg_catalog.current_setting('data_directory'::pg_text)) /* */",
    'RETURN 1 // $rr_cypher',
    'RETURN 1 /* ****/ + pg_catalog.pg_backend_pid() /* */',
    'MATCH (n) RETURN n /* **/ UNION ALL RETURN pg_catalog.pg_backend_pid() /* */',
    'MATCH (a) /* **/ -[*]->(b) /* */ RETURN a',
]


def _body(plan) -> str:
    """The Cypher text a plan sends to AGE: what its dollar quote holds."""
    match = _BODY.search(plan.statements[plan.result_index - (1 if plan.prepared_name else 0)])
    assert match is not None
    return match.group(2)


class TestCommentsNeverReachAge:
    @pytest.mark.parametrize('cypher', REFUSED_INPUTS)
    @pytest.mark.parametrize('mode', [SAFE, RAW])
    def test_each_input_is_refused_or_sent_comment_free(self, cypher, mode):
        # This grammar keeps '/* x **/' open where AGE closes it: what the firewall judged must be what AGE runs
        try:
            plan = age.translate(cypher, mode=mode, graph_name='g')
        except age.AgeTranslationError:
            return
        body = _body(plan)
        assert '/*' not in body and '*/' not in body and '//' not in body
        # No Postgres function reaches AGE on either path
        assert 'pg_' not in body

    def test_a_function_after_a_comment_sends_only_what_the_firewall_saw(self):
        plan = age.translate('RETURN 1 /* x **/ + pg_catalog.pg_backend_pid() /* */', graph_name='g', limit=11)
        assert _body(plan) == 'RETURN 1 '
        facts = age.analyze('RETURN 1 /* x **/ + pg_catalog.pg_backend_pid() /* */')
        assert facts.query == 'RETURN 1 ' and facts.function_names == set()

    def test_a_union_after_a_comment_sends_only_the_first_branch_the_firewall_saw(self):
        cypher = 'MATCH (n) RETURN n /* **/ UNION ALL RETURN pg_catalog.pg_backend_pid() /* */'
        assert _body(age.translate(cypher, graph_name='g')) == 'MATCH (n) RETURN n '

    def test_a_hidden_variable_length_pattern_never_reaches_age(self):
        plan = age.translate('MATCH (a) /* **/ -[*]->(b) /* */ RETURN a', mode=RAW, graph_name='g')
        assert _body(plan) == 'MATCH (a) RETURN a'

    def test_ordinary_comments_still_work_and_are_not_sent(self):
        plan = age.translate('MATCH (n) /* note */ RETURN n.name AS name // trailing', graph_name='g')
        assert _body(plan) == 'MATCH (n) RETURN n.name AS name '
        assert plan.columns == ['name']
        plan = age.translate('MATCH (n) WITH n/**/DELETE n', mode=RAW, graph_name='g')
        assert _body(plan) == 'MATCH (n) WITH n DELETE n'
        assert age.analyze('MATCH (n) WITH n/**/DELETE n').write_clauses == {'DELETE'}

    def test_a_comment_in_params_text_is_dropped_on_the_prepared_path(self):
        plan = age.translate('MATCH (n) /* who */ WHERE n.a = $x RETURN n.a AS a', params={'x': 1}, graph_name='g')
        assert _body(plan) == 'MATCH (n) WHERE n.a = $x RETURN n.a AS a'

    def test_plain_spacing_is_sent_as_written(self):
        # The mutation pair: text with no comment and only spaces, tabs and line breaks is sent unchanged
        cypher = 'MATCH (n)\n\tWHERE n.a = 1\r\nRETURN n.a AS a'
        assert _body(age.translate(cypher, graph_name='g')) == cypher
        assert age.analysis.canonical_cypher(cypher) is cypher

    def test_a_unicode_space_is_sent_as_one_plain_space(self):
        # The grammar reads U+00A0 and U+2028 as whitespace; AGE's scanner may not, so neither is sent
        assert _body(age.translate('RETURN\u00a01\u2028AS x', graph_name='g')) == 'RETURN 1 AS x'

    def test_a_query_of_only_a_comment_is_empty(self):
        with pytest.raises(age.AgeTranslationError, match='Empty'):
            age.analyze('/* nothing */')

    def test_invalid_graph_name_rejected(self):
        with pytest.raises(age.AgeTranslationError, match='Invalid graph name'):
            age.translate('MATCH (n) RETURN n', graph_name='bad-name; DROP')

    def test_unserialisable_params_rejected(self):
        with pytest.raises(age.AgeTranslationError, match='JSON-serialisable'):
            age.translate('MATCH (n) WHERE n.a = $x RETURN n', params={'x': object()}, graph_name='g')


# ---------------------------------------------------------------------------
# decode
# ---------------------------------------------------------------------------


class TestDecode:
    def test_vertex(self):
        value = age.decode_agtype('{"id": 1, "label": "P", "properties": {"a": 3, "name": "x"}}::vertex')
        assert value == {'id': 1, 'label': 'P', 'properties': {'a': 3, 'name': 'x'}}

    def test_edge_carries_endpoints(self):
        value = age.decode_agtype('{"id": 5, "label": "K", "end_id": 2, "start_id": 1, "properties": {"w": 2}}::edge')
        assert value['start_id'] == 1
        assert value['end_id'] == 2
        assert value['properties'] == {'w': 2}

    def test_scalars_and_null(self):
        # Plain equality on purpose: decode converts agtype numerics through
        # Decimal -> float, which is exact for these literals, and
        # pytest.approx consults sys.modules['numpy'] at call time — under the
        # full xdist gate another worker test can leave a stubbed numpy there,
        # making approx itself blow up.
        assert age.decode_agtype('"alice"') == 'alice'
        assert age.decode_agtype('3.14') == 3.14
        assert age.decode_agtype('42') == 42
        assert age.decode_agtype('true') is True
        assert age.decode_agtype(None) is None

    def test_nested_containers(self):
        assert age.decode_agtype('[1, {"a": [2, 3]}]') == [1, {'a': [2, 3]}]

    def test_string_escapes_decoded(self):
        # agtype STRING follows the JSON string grammar; escapes must decode
        # to the real characters, not survive as literal backslash sequences.
        assert age.decode_agtype('"a\\nb"') == 'a\nb'
        assert age.decode_agtype('"say \\"hi\\""') == 'say "hi"'
        assert age.decode_agtype('"caf\\u00e9"') == 'café'
        value = age.decode_agtype('{"properties": {"k\\"ey": "v1\\tv2"}}::vertex')
        assert value['properties'] == {'k"ey': 'v1\tv2'}

    def test_decode_row_keys_by_display_names(self):
        plan = age.translate('MATCH (n) RETURN n.name AS name, n.age', graph_name='g')
        row = age.decode_row(plan, ('"alice"', '3'))
        assert row == {'name': 'alice', 'n.age': 3}

    def test_bad_agtype_raises(self):
        with pytest.raises(age.AgeTranslationError, match='agtype syntax error'):
            age.decode_agtype('{"unterminated')
