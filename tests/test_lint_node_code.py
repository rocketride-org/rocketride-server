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

"""
The node-code lint (plan 4.3): red on each rule's fixture, green on every catalog node.

Each fixture is a minimal node package written to ``tmp_path``; the lint parses
it and never imports it.
"""

import importlib.util
import json
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / 'scripts' / 'lint-node-code.py'
SPEC = importlib.util.spec_from_file_location('lint_node_code', SCRIPT)
LINT = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(LINT)

NODES_ROOT = Path(__file__).parents[1] / 'nodes' / 'src' / 'nodes'


# =============================================================================
# Helpers
# =============================================================================


def write_node(tmp_path: Path, sources: dict, services: dict | None = None) -> Path:
    """Write a fixture node package: ``{file name: source}`` plus a services.json."""
    node = tmp_path / 'fixture_node'
    node.mkdir()
    (node / '__init__.py').write_text('', encoding='utf-8')
    for name, source in sources.items():
        (node / name).write_text(textwrap.dedent(source), encoding='utf-8')
    (node / 'services.json').write_text(
        json.dumps(services or {'title': 'Fixture', 'protocol': 'fixture://', 'properties': []}), encoding='utf-8'
    )
    return node


def rules(node: Path) -> list:
    """Return the rule ids the lint reports for a node, in order."""
    return [f.rule for f in LINT.lint_node(node)]


# =============================================================================
# The plan's two named fixtures
# =============================================================================


def test_a_host_keyed_module_cache_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = {}

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        host = self.config.host
                        if host not in _CLIENTS:
                            _CLIENTS[host] = object()
                        self.client = _CLIENTS[host]

                    def endGlobal(self):
                        self.client = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_glb_read_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.provider = self.glb.logicalType
            """
        },
    )
    assert rules(node) == ['glb-pipetype']


# =============================================================================
# One fixture per remaining rule
# =============================================================================


def test_a_pipetype_read_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def describe(self):
                        return self.instance.pipeType['id']
            """
        },
    )
    assert rules(node) == ['glb-pipetype']


def test_a_global_rebound_from_config_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENT = None

                class IGlobal:
                    def beginGlobal(self):
                        global _CLIENT
                        _CLIENT = make_client(self.config.host)
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_an_lru_cache_keyed_from_config_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from functools import lru_cache

                @lru_cache(maxsize=8)
                def _client(host):
                    return object()

                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        self.handle = _client(cfg.host)

                    def endGlobal(self):
                        self.handle = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_bag_write_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'chat.py': """
                class Chat:
                    def __init__(self, bag):
                        bag['chat'] = self
            """
        },
    )
    assert rules(node) == ['bag-write']


def test_a_bag_delete_and_update_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def endGlobal(self):
                        del self.IEndpoint.endpoint.bag['x']
                        self.IEndpoint.endpoint.bag.update(y=1)
            """
        },
    )
    assert rules(node) == ['bag-write', 'bag-write']


def test_a_class_level_mutable_on_iinstance_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    rows = []
                    seen: dict = {}
                    name: str = ''
            """
        },
    )
    assert rules(node) == ['class-mutable', 'class-mutable']


def test_print_and_logging_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'helper.py': """
                import logging

                def report(x):
                    print(x)
            """
        },
    )
    assert rules(node) == ['print-logging', 'print-logging']


def test_a_schemas_own_fields_are_not_a_credential(tmp_path):
    """A tuple of column names read off a schema is nobody's secret, and the lint says nothing."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                SCHEMA = type('S', (), {'fields': ('id', 'name')})

                @functools.lru_cache(maxsize=8)
                def compiled(fields):
                    return fields

                def columns():
                    return compiled(SCHEMA.fields)
            """
        },
    )
    assert rules(node) == []


def test_a_memoised_function_keyed_by_a_credential_is_refused(tmp_path):
    """A cache in module scope keyed by the caller's own secret: shared by every control, and kept."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.lru_cache(maxsize=32)
                def compiled(secrets):
                    return secrets

                def redact(creds):
                    return compiled(frozenset(creds.fields['apikey']))
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_memoised_function_keyed_by_a_token_a_name_holds_is_refused(tmp_path):
    """The taint follows the name a node keeps a credential under, as the config rule's does."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def signer(token):
                    return token

                def sign(creds):
                    material = creds.fields['pat']
                    return signer(material)
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_name_given_something_else_is_no_longer_a_credential(tmp_path):
    """The taint is read where the call is, so a name reassigned before it carries nothing.

    This is what a flow-insensitive walker got wrong: it answered "was this name ever assigned
    from a credential" over the whole function, so the call below was reported although the value
    reaching it is a constant -- and the only way to satisfy it was to invent a second name.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def compiled(value):
                    return value

                def label(creds):
                    key = creds.fields['pat']
                    key = 'public'
                    return compiled(key)
            """
        },
    )
    assert rules(node) == []


def test_a_name_reassigned_after_the_call_is_still_a_credential_at_it(tmp_path):
    """The other direction of the same question: what matters is the value at the call.

    A walker that simply dropped the taint on any later assignment would miss this, which is the
    shape that actually leaks -- the credential reaches the process-wide cache, and the name is
    tidied up afterwards.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def compiled(value):
                    return value

                def label(creds):
                    key = creds.fields['pat']
                    answer = compiled(key)
                    key = 'public'
                    return answer
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_credential_assigned_in_one_branch_is_a_credential_after_it(tmp_path):
    """Branches join: tainted on either side is tainted at the call below both."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def compiled(value):
                    return value

                def label(creds, hosted):
                    if hosted:
                        key = creds.fields['pat']
                    else:
                        key = 'public'
                    return compiled(key)
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_credential_a_later_pass_of_a_loop_assigns_is_seen_on_the_first(tmp_path):
    """A loop is iterated until the set stops growing, so the call sees what pass two would bring.

    Reading the body once in statement order would call ``key`` clean at the call, because the
    assignment that taints it comes after -- and on the second pass it carries the credential.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def compiled(value):
                    return value

                def label(creds, rounds):
                    key = 'public'
                    for _ in rounds:
                        answer = compiled(key)
                        key = creds.fields['pat']
                    return answer
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_credential_a_deferred_body_closes_over_is_still_refused(tmp_path):
    """A nested function may run at any later point, so it is read with the whole function's taint.

    Flow sensitivity cannot say when a closure runs, so it gets the flow-insensitive answer, which
    is never less than before: the call below is reported even though the assignment that taints
    the name comes after the ``def``.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def compiled(value):
                    return value

                def label(creds):
                    def later():
                        return compiled(key)

                    key = creds.fields['pat']
                    return later
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_credential_in_one_element_of_an_unpacking_taints_only_its_own_name(tmp_path):
    """``a, b = creds.token, 'public'`` binds each name from its own element, not from both."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def compiled(value):
                    return value

                def label(creds):
                    secret, public = creds.fields['pat'], 'public'
                    return compiled(public), secret
            """
        },
    )
    assert rules(node) == []


# =============================================================================
# Where the flow cannot be followed exactly, the taint is kept.
#
# Each of these is a shape a flow-sensitive walker can talk itself out of, and
# every one of them was silent on the first version of the pass. The rule they
# share: reporting a clean call wastes an author's time, and missing a dirty one
# lets a credential reach a process-wide cache, so the two mistakes are not
# traded evenly.
# =============================================================================


#: The memoised function the taint cases call; what reaches it is what each of them is about.
_MEMOISED = """
import functools


@functools.cache
def compiled(value):
    return value
"""


def taint_case(tmp_path, body: str) -> list:
    """Lint one function against a memoised helper, and return the rules reported.

    Each piece is dedented on its own and then joined. Concatenating two differently indented
    blocks and dedenting the result removes nothing, because they share no common prefix -- the
    fixtures were written that way at first and every one of them was invalid Python, which the
    lint reported as a ``syntax`` finding rather than as the shape under test.
    """
    source = _MEMOISED + '\n' + textwrap.dedent(body)
    compile(source, 'client.py', 'exec')  # a fixture that does not parse tests nothing
    # Its own directory each time, so one test may read more than one shape
    root = Path(tmp_path) / f'case{len(list(Path(tmp_path).glob("case*")))}'
    root.mkdir(parents=True)
    return rules(write_node(root, {'client.py': source}))


def test_a_comprehension_variable_carries_what_it_iterates(tmp_path):
    """A comprehension binds its own name, and a generator's body runs when it is consumed."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            return [compiled(t) for t in creds.fields.values()]
        """,
    ) == ['module-cache']


def test_a_generator_built_before_the_taint_is_consumed_after_it(tmp_path):
    """The generator is built on a clean name and consumed after the name is given a credential."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'
            gen = (compiled(key) for _ in range(1))
            key = creds.fields['pat']
            return list(gen)
        """,
    ) == ['module-cache']


def test_a_swap_moves_the_taint_rather_than_dropping_it(tmp_path):
    """``key, other = other, key`` reads both elements against the set from before the line."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']
            key, other = 'public', key
            return compiled(other)
        """,
    ) == ['module-cache']


def test_a_starred_target_is_a_name_like_any_other(tmp_path):
    """``first, *rest = ...`` binds ``rest``, which was invisible to everything reading targets."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            first, *rest = creds.fields.values()
            return compiled(tuple(rest))
        """,
    ) == ['module-cache']


def test_a_bare_annotation_assigns_nothing_and_clears_nothing(tmp_path):
    """``key: str`` is an annotation: it leaves the set exactly as it was."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']
            key: str
            return compiled(key)
        """,
    ) == ['module-cache']


def test_a_break_leaves_the_loop_from_the_middle(tmp_path):
    """The set after a loop is not the set at the end of its body: ``break`` leaves before the tidy-up."""
    assert taint_case(
        tmp_path,
        """
        def label(creds, xs):
            key = 'public'
            for x in xs:
                key = creds.fields['pat']
                if x:
                    break
                key = 'public'
            return compiled(key)
        """,
    ) == ['module-cache']


def test_a_continue_leaves_the_body_from_the_middle(tmp_path):
    """Same for ``continue``: the next pass starts with what the jump carried."""
    assert taint_case(
        tmp_path,
        """
        def label(creds, xs):
            key = 'public'
            for x in xs:
                compiled(key)
                key = creds.fields['pat']
                if x:
                    continue
                key = 'public'
        """,
    ) == ['module-cache']


def test_a_try_body_can_leave_before_its_tidy_up(tmp_path):
    """An exception leaves the body from the middle, so the handler sees the untidied name."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'
            try:
                key = creds.fields['pat']
                risky()
                key = 'public'
            except Exception:
                return compiled(key)
        """,
    ) == ['module-cache']


def test_a_finally_runs_whatever_the_body_did(tmp_path):
    """``finally`` runs on the way out, including out of the middle of the body."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'
            try:
                key = creds.fields['pat']
                risky()
                key = 'public'
            finally:
                compiled(key)
        """,
    ) == ['module-cache']


def test_a_suppressing_with_carries_on_after_its_body_leaves(tmp_path):
    """``with suppress(...)`` swallows the exception, so the line after it sees the untidied name."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'
            with suppress(Exception):
                key = creds.fields['pat']
                risky()
                key = 'public'
            return compiled(key)
        """,
    ) == ['module-cache']


def test_a_name_a_nested_function_writes_is_never_clean(tmp_path):
    """A nested ``def`` runs when something calls it, so no line of the outer one holds it clean."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'

            def setk():
                nonlocal key
                key = creds.fields['pat']

            setk()
            return compiled(key)
        """,
    ) == ['module-cache']


def test_a_loop_test_is_read_with_what_the_body_leaves(tmp_path):
    """``while compiled(key)`` runs again after the body, so its test sees the body's taint."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'
            while compiled(key):
                key = creds.fields['pat']
        """,
    ) == ['module-cache']


def test_a_walrus_binds_where_it_stands(tmp_path):
    """``send(key := creds.token)`` taints ``key`` from that point, after a clean assignment."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']
            key = 'public'
            send(key := creds.fields['pat'])
            return compiled(key)
        """,
    ) == ['module-cache']


def test_a_deferred_body_is_read_through_its_compound_statements(tmp_path):
    """A nested ``def``'s own ``if`` and ``try`` are marked, because nothing else marks them.

    Statements inside a statement are left to the walker, which reaches each with its own set --
    but only where the walker goes, and under a nested ``def`` it does not go at all: that body is
    marked in one pass or not at all. Skipping its statements there left every call inside one of
    them with no set, which reads as no taint, so the credential this closure holds went unseen.
    """
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']

            def later():
                if True:
                    return compiled(key)

            return later
        """,
    ) == ['module-cache']
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']

            def later():
                try:
                    return compiled(key)
                except Exception:
                    return None

            return later
        """,
    ) == ['module-cache']


def test_a_function_two_deep_is_read_as_well(tmp_path):
    """The marking is done once at the outermost deferred body, so it has to reach all the way in."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']

            def outer():
                def inner():
                    return compiled(key)

                return inner

            return outer
        """,
    ) == ['module-cache']


# -----------------------------------------------------------------------------
# One statement's header, where taint only grows.
#
# Each of these is a name bound inside a header and read by a later part of THAT
# header. They are one class with one rule behind them, which is why they sit
# together: fixing them one at a time is what kept opening the next.
# -----------------------------------------------------------------------------


def test_a_walrus_chain_in_one_statement_is_followed_to_its_end(tmp_path):
    """``(a := creds.token), (b := a), compiled(b)`` taints both, so the call is not clean."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            a = creds.fields['pat']
            b = a
            a = 'p'
            b = 'p'
            return (a := creds.fields['pat']), (b := a), compiled(b)
        """,
    ) == ['module-cache']


def test_a_walrus_chain_is_followed_whatever_the_textual_order(tmp_path):
    """``compiled((b := (a := creds.token)))`` binds the inner one first, so order cannot be relied on."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            a = creds.fields['pat']
            b = a
            a = 'p'
            b = 'p'
            return compiled((b := (a := creds.fields['pat'])))
        """,
    ) == ['module-cache']


def test_a_walrus_in_a_loop_test_is_fed_by_the_loop_body(tmp_path):
    """``while (k := src):`` binds from ``src``, which the body taints on the pass before."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            src = 'p'
            k = creds.fields['pat']
            k = 'p'
            while (k := src):
                compiled(k)
                src = creds.fields['pat']
        """,
    ) == ['module-cache']


def test_a_walrus_in_an_except_type_binds_for_the_handler(tmp_path):
    """``except pick(key := creds.token):`` binds ``key`` for the body below it."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']
            key = 'p'
            try:
                risky()
            except pick(key := creds.fields['pat']):
                return compiled(key)
        """,
    ) == ['module-cache']


def test_a_later_with_item_reads_what_an_earlier_one_bound(tmp_path):
    """``with opened(tok) as key, closing(compiled(key)) as c:`` reads ``key`` in the same header."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']
            key = 'p'
            tok = creds.fields['pat']
            with opened(tok) as key, closing(compiled(key)) as c:
                pass
        """,
    ) == ['module-cache']


def test_a_later_assignment_target_reads_an_earlier_one(tmp_path):
    """``key = d[compiled(key)] = creds.token`` binds ``key`` and reads it in the same statement."""
    assert taint_case(
        tmp_path,
        """
        def label(creds, d):
            key = d[compiled(key)] = creds.fields['pat']
        """,
    ) == ['module-cache']


def test_a_later_loop_target_reads_an_earlier_one(tmp_path):
    """``for key, d[compiled(key)] in creds.fields.items():`` does the same in a loop header."""
    assert taint_case(
        tmp_path,
        """
        def label(creds, d):
            for key, d[compiled(key)] in creds.fields.items():
                pass
        """,
    ) == ['module-cache']


def test_a_walrus_in_one_except_clause_reaches_a_later_clause(tmp_path):
    """Every clause's type is evaluated in turn until one matches, so the clauses are one header."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            try:
                risky()
            except pick(key := creds.fields['pat']):
                pass
            except other(compiled(key)):
                pass
        """,
    ) == ['module-cache']


def test_a_client_built_in_a_definitions_own_header_is_read(tmp_path):
    """A decorator, a default, an annotation or a base runs where the definition stands.

    Two cases in one, because they had different causes. A definition at a function's top level
    was never read: the walker recursed straight into the body. One inside an ``if`` or ``try`` was
    read only by accident, because the enclosing statement's whole subtree was walked -- and
    narrowing that walk to stop the double report took the accident away with it. The header is
    read deliberately now, wherever the definition stands.
    """
    node = write_node(
        tmp_path,
        {
            'top_level.py': """
                import httpx

                @deco(httpx.Client())
                def inner():
                    pass
            """,
            'inside_an_if.py': """
                import httpx

                def build(h):
                    if h:
                        @deco(httpx.Client())
                        def inner():
                            pass

                        return inner
            """,
        },
    )
    # trust_env and the cookie store, once each, for each of the two clients
    assert rules(node) == ['http-client', 'http-client', 'http-client', 'http-client']


def test_the_findings_made_before_a_rule_fails_are_kept(tmp_path):
    """A rule's accident must not hide the other rules' work on the same file.

    The file is reported as unreadable, and what the rules that ran before the failure found is
    reported with it: those findings are as true as they were. Dropping them would be the same
    mistake as losing the other files, one scale smaller.
    """
    # An elif chain nests one level per branch, which is what the interpreter gives up on; a run
    # of plain ifs is flat and costs nothing, so it would not make the point.
    chain = ['def label(creds, n):', "    key = creds.fields['pat']", '    answer = compiled(key)']
    chain += ['    if n == 0:', '        pass']
    chain += [line for i in range(1, 900) for line in (f'    elif n == {i}:', '        pass')]
    chain += ['    return answer']
    node = write_node(tmp_path, {'deep.py': _MEMOISED + '\n' + '\n'.join(chain) + '\n'})
    assert sorted(f.rule for f in LINT.lint_node(node)) == ['module-cache', 'unreadable']


def test_a_file_that_cannot_be_read_at_all_is_one_finding(tmp_path):
    """Not only a parse error: a file the reader itself refuses is this file's finding.

    A byte no decoder accepts, a file that went away between the listing and the read, a parser
    that gives up on deeply nested source -- each is one finding on that file, and the other
    files keep theirs. Anything else loses 145 folders to one accident.
    """
    node = write_node(tmp_path, {'fine.py': "def ok(creds):\n    return creds.fields['pat']\n"})
    (node / 'broken.py').write_bytes(b"x = '\xff\xfe not valid utf-8'\n")
    assert [f'{Path(f.path).name}: {f.rule}' for f in LINT.lint_node(node)] == ['broken.py: unreadable']


def test_a_loop_target_is_not_paired_with_the_sequence_it_walks(tmp_path):
    """``for a, b in [(x, y), (p, q)]`` binds a and b from each element, not from the two elements.

    Element-wise pairing is right for an assignment and wrong for a loop: the sequence is what is
    iterated OVER. Pairing the first name with the first element and the second with the second
    said something untrue about both, and on this loop it called a credential clean.
    """
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            for public, material in [('tag', creds.fields['pat']), ('tag', 'public')]:
                compiled(material)
        """,
    ) == ['module-cache']


def test_a_walrus_is_read_by_the_rest_of_its_own_statement(tmp_path):
    """``(key := creds.token), compiled(key)`` passes the credential, so the call is not clean.

    Python evaluates the walrus first. Marking the statement's expressions and then scanning for
    the walrus recorded the clean set on the call, so the scan has to come first.
    """
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = creds.fields['pat']
            key = 'public'
            return (key := creds.fields['pat']), compiled(key)
        """,
    ) == ['module-cache']


def test_a_client_built_in_an_except_clause_is_read(tmp_path):
    """A handler's type belongs to the handler, so nothing else reaches it.

    ``except errors.get(httpx.Client()):`` builds a client in the one place neither the statement
    walker nor the statement-yielding helper looks: the type is not an expression of the ``Try``,
    and it is not in the handler's body either.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build(errors):
                    try:
                        pass
                    except errors.get(httpx.Client()):
                        pass
            """
        },
    )
    # trust_env and the cookie store, once each
    assert rules(node) == ['http-client', 'http-client']


def test_a_starred_element_on_both_sides_pairs_with_nothing(tmp_path):
    """``a, *b = *toks, 'p'`` cannot be paired one to one, so the whole value taints both names."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            toks = creds.fields.values()
            a, *b = *toks, 'p'
            return compiled(tuple(b))
        """,
    ) == ['module-cache']


def test_source_nested_past_the_limit_is_still_read_as_far_as_it_goes(tmp_path):
    """A file the interpreter cannot walk is named, and nothing else loses its findings.

    A chain of several hundred ``elif``s raises ``RecursionError`` out of a rule that has nothing
    to do with it. That used to end the whole run, so one file's accident read as every other
    file being clean -- here the credential in ``other.py`` would have gone unreported. The file
    that cannot be read is named as a finding of its own, the run carries on, and that file keeps
    what the rules which ran before the failure had already found: it holds a credential either
    way, and the rule that gave up is not a reason to stop saying so.
    """
    chain = ['def label(creds, n):', "    key = creds.fields['pat']", '    if n == 0:', '        pass']
    chain += [line for i in range(1, 900) for line in (f'    elif n == {i}:', '        pass')]
    chain += ['    if n:', '        return compiled(key)']
    node = write_node(
        tmp_path,
        {
            'deep.py': _MEMOISED + '\n' + '\n'.join(chain) + '\n',
            'other.py': _MEMOISED + "\n\ndef other(creds):\n    key = creds.fields['pat']\n    return compiled(key)\n",
        },
    )
    # deep.py keeps what the rules found before the one that gave up, which is why it is here
    # twice: the credential it really does hold, and the note that the file could not be finished.
    assert sorted(f'{Path(f.path).name}: {f.rule}' for f in LINT.lint_node(node)) == [
        'deep.py: module-cache',
        'deep.py: unreadable',
        'other.py: module-cache',
    ]


# =============================================================================
# Shapes the flow-insensitive walker missed, which this one reads.
# =============================================================================


def test_an_augmented_assignment_adds_a_credential_to_a_clean_name(tmp_path):
    """``key += creds.token`` makes ``key`` carry it, whatever it held before."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            key = 'public'
            key += creds.fields['pat']
            return compiled(key)
        """,
    ) == ['module-cache']


def test_a_walrus_in_a_test_is_a_credential_in_the_branch(tmp_path):
    """``if (key := creds.token):`` binds a credential for the body below it."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            if (key := creds.fields['pat']):
                return compiled(key)
        """,
    ) == ['module-cache']


def test_a_with_target_carries_what_the_context_was_given(tmp_path):
    """``with opened(creds.token) as key:`` binds ``key`` from a credential."""
    assert taint_case(
        tmp_path,
        """
        def label(creds):
            with opened(creds.fields['pat']) as key:
                return compiled(key)
        """,
    ) == ['module-cache']


def test_the_async_forms_are_read_like_the_others(tmp_path):
    """``async with`` and ``async for`` bind names the same way, and were read by neither pass."""
    assert taint_case(
        tmp_path,
        """
        async def label(creds):
            async with opened(creds.fields['pat']) as key:
                compiled(key)
            async for t in creds.fields.values():
                compiled(t)
        """,
    ) == ['module-cache', 'module-cache']


def test_a_per_caller_store_for_the_same_patterns_is_not_refused(tmp_path):
    """The fix the rule asks for: the store belongs to one control and goes when it ends."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                class Redactor:
                    def __init__(self):
                        self._patterns = {}

                    def pattern(self, secrets):
                        found = self._patterns.get(secrets)
                        if found is None:
                            found = self._patterns[secrets] = frozenset(secrets)
                        return found

                def redact(creds, redactor):
                    return redactor.pattern(frozenset(creds.fields['apikey']))
            """
        },
    )
    assert rules(node) == []


def test_an_httpx_client_without_trust_env_is_refused(tmp_path):
    """Left to itself an httpx client follows HTTP_PROXY and takes its roots from SSL_CERT_FILE."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    return httpx.Client(headers={'authorization': key}, cookies=no_cookies())
            """
        },
    )
    assert rules(node) == ['http-client']


def test_an_httpx_client_without_a_refusing_cookie_store_is_refused(tmp_path):
    """A client one caller shares would send a cookie the provider set with every later request."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build(key):
                    return httpx.Client(trust_env=False, headers={'authorization': key})
            """
        },
    )
    assert rules(node) == ['http-client']


def test_an_empty_cookie_dictionary_is_not_a_store_that_refuses(tmp_path):
    """``cookies={}`` builds httpx's own store, which keeps everything a provider sets."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build():
                    return httpx.Client(trust_env=False, cookies={})
            """
        },
    )
    assert rules(node) == ['http-client']


def test_every_kind_of_client_a_node_builds_is_read(tmp_path):
    """httpx, httpx2 and the SDKs' wrappers: each takes both arguments, so each is checked."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx
                import httpx2
                from openai import DefaultAsyncHttpxClient, DefaultHttpxClient

                def build():
                    return (
                        httpx.AsyncClient(),
                        httpx2.Client(),
                        DefaultHttpxClient(),
                        DefaultAsyncHttpxClient(),
                    )
            """
        },
    )
    # Two findings each: no trust_env and no cookie store
    assert rules(node) == ['http-client'] * 8


def test_a_client_that_is_not_an_http_client_is_left_alone(tmp_path):
    """A ``Client`` from a provider's SDK is a different thing and takes neither argument."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                from google.cloud import storage

                def build(credentials):
                    return storage.Client(project='p', credentials=credentials)
            """
        },
    )
    assert rules(node) == []


def test_a_client_built_with_both_is_not_reported(tmp_path):
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build():
                    return httpx.Client(trust_env=False, cookies=no_cookies(), timeout=30)
            """
        },
    )
    assert rules(node) == []


def test_a_client_inside_a_try_is_reported_once(tmp_path):
    """One client is one finding, wherever it stands.

    The walker reads each statement and then read that statement's whole subtree, while the helper
    that hands it statements already yields the ones inside an ``if``, ``try``, ``with`` or ``for``.
    So a client built inside any of those was reported twice. It did not show when the rule landed
    because every client in the catalog stood at a function's top level -- it would have shown on
    the next node that built one in a ``try``.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build():
                    try:
                        return httpx.Client()
                    except Exception:
                        return None
            """
        },
    )
    # trust_env and the cookie store, once each
    assert rules(node) == ['http-client', 'http-client']


def test_a_requests_session_built_directly_is_refused(tmp_path):
    """``requests`` keeps a cookie through a redirect in a store of its own; the helper does not."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import requests

                def build():
                    session = requests.Session()
                    session.trust_env = False
                    return session
            """
        },
    )
    assert rules(node) == ['http-client']


def test_a_redirect_following_client_with_a_credential_header_of_its_own_is_refused(tmp_path):
    """Authorization is dropped off-origin by httpx itself and nothing else is: the rest is the node's."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                    )
            """
        },
    )
    assert rules(node) == ['http-client']


def test_a_redirect_following_client_that_takes_its_headers_off_is_not_reported(tmp_path):
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key, strip):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                        event_hooks={'request': [strip]},
                    )
            """
        },
    )
    assert rules(node) == []


def test_two_classes_of_the_same_name_in_one_file_are_told_apart(tmp_path):
    """``Client`` means whichever ``Client`` is bound where the call is written, not either one.

    A file that imports httpx's ``Client`` in one function and the storage SDK's in another binds
    the same word to two classes. Reading the file's imports as one set makes the SDK's client
    answer for httpx's rules, which it does not take, and the node cannot satisfy the lint at all.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                def over_http(key):
                    from httpx import Client

                    from ai.common.utils import no_cookies

                    return Client(trust_env=False, cookies=no_cookies())

                def over_the_sdk(project):
                    from google.cloud.storage import Client

                    return Client(project=project)
            """
        },
    )
    assert rules(node) == []


def test_a_session_of_another_library_is_not_a_requests_session(tmp_path):
    """``Session`` bound to boto3's is boto3's, in a file that uses ``requests`` as well."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import requests

                from ai.common.utils import no_cookie_session

                def http():
                    return no_cookie_session()

                def aws():
                    from boto3 import Session

                    return Session(region_name='eu-central-1')
            """
        },
    )
    assert rules(node) == []


def test_a_client_behind_an_alias_is_read_through_it(tmp_path):
    """An alias is a name for the same class: both forms of it take the same two rules.

    ``from httpx import Client as HC`` and ``import httpx as h`` both build the client this rule
    exists for, and a rule that matches the spelling rather than what it is bound to is satisfied
    by renaming the import.
    """
    node = write_node(
        tmp_path,
        {
            'named.py': """
                from httpx import AsyncClient as HC

                def build():
                    return HC()
            """,
            'module.py': """
                import httpx as h

                def build():
                    return h.Client()
            """,
        },
    )
    assert rules(node) == ['http-client', 'http-client', 'http-client', 'http-client']


def test_a_cookie_store_that_keeps_everything_is_not_a_store_that_refuses(tmp_path):
    """A jar built with no policy keeps what it is given: naming the class is not the promise.

    ``CookieJar()`` takes the library's default policy, whose ``allowed_domains`` is unset, which
    admits every domain. Only the refusing policy -- or the shared helper that holds it -- answers
    the rule, so the jar must be read for its policy and not for its name.
    """
    node = write_node(
        tmp_path,
        {
            'bare.py': """
                import httpx

                from http.cookiejar import CookieJar

                def build():
                    return httpx.Client(trust_env=False, cookies=CookieJar())
            """,
            'unset.py': """
                import httpx

                from http.cookiejar import CookieJar, DefaultCookiePolicy

                def build():
                    return httpx.Client(trust_env=False, cookies=CookieJar(policy=DefaultCookiePolicy()))
            """,
            'spelled_out.py': """
                import httpx

                from http.cookiejar import CookieJar, DefaultCookiePolicy

                def build():
                    return httpx.Client(
                        trust_env=False,
                        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
                    )
            """,
        },
    )
    assert rules(node) == ['http-client', 'http-client']


def test_a_hook_configuration_with_no_request_hook_is_not_protection(tmp_path):
    """What takes a credential header off a redirect is a request hook, so an empty map is none.

    ``event_hooks={}`` and a map holding only response hooks configure nothing that runs before a
    request leaves, so neither answers the rule; the argument being present is not the point.
    """
    node = write_node(
        tmp_path,
        {
            'empty.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                        event_hooks={},
                    )
            """,
            'response_only.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key, log):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                        event_hooks={'response': [log]},
                    )
            """,
        },
    )
    assert rules(node) == ['http-client', 'http-client']


def test_the_headers_read_for_a_credential_are_the_names_and_not_the_values(tmp_path):
    """``Authorization`` is the one header httpx takes off itself, whatever its value is called.

    Reading the whole headers expression makes the name of the variable holding the token decide
    the finding, so a node could clear the rule by renaming a local -- and a node that really does
    carry a credential header of its own could hide it by naming the value something dull.
    """
    node = write_node(
        tmp_path,
        {
            'authorization.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(token):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'Authorization': token},
                    )
            """,
            'its_own.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(dull):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'X-Api-Key': dull},
                    )
            """,
        },
    )
    assert rules(node) == ['http-client']


def test_a_headers_mapping_built_a_line_above_the_call_is_the_same_mapping(tmp_path):
    """Two lines or one is a matter of taste, so the rule reads both the same way.

    Most of these are written as a name assigned just above the call, and a rule that read only
    the inline form would report the shorter half of identical code. A name bound once to a
    literal is read through; one assigned twice is dropped rather than guessed at, since this
    walker is not flow-sensitive and a finding on a guess is worse than a miss.
    """
    node = write_node(
        tmp_path,
        {
            'assigned.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    headers = {'x-api-key': key}
                    return httpx.Client(
                        trust_env=False, cookies=no_cookies(), follow_redirects=True, headers=headers
                    )
            """,
            'filled_in.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    headers = {}
                    headers['X-Api-Key'] = key
                    return httpx.Client(
                        trust_env=False, cookies=no_cookies(), follow_redirects=True, headers=headers
                    )
            """,
            'authorization_only.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(token):
                    headers = {'Authorization': token}
                    return httpx.Client(
                        trust_env=False, cookies=no_cookies(), follow_redirects=True, headers=headers
                    )
            """,
            'not_following.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    headers = {'x-api-key': key}
                    return httpx.Client(trust_env=False, cookies=no_cookies(), headers=headers)
            """,
        },
    )
    assert rules(node) == ['http-client', 'http-client']


def test_a_urllib_opener_that_follows_the_environments_proxy_is_refused(tmp_path):
    """The default handlers read HTTP_PROXY and HTTPS_PROXY; a node's requests carry a credential."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import urllib.request

                def opener():
                    return urllib.request.build_opener(urllib.request.HTTPRedirectHandler)

                def fetch(url):
                    return urllib.request.urlopen(url)
            """
        },
    )
    assert rules(node) == ['urllib-proxy', 'urllib-proxy']


def test_a_urllib_opener_with_no_proxies_is_what_a_node_sends_on(tmp_path):
    """``ProxyHandler({})`` says it outright: the address is the node's and its connection's."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import urllib.request

                def opener():
                    return urllib.request.build_opener(
                        urllib.request.ProxyHandler({}), urllib.request.HTTPRedirectHandler
                    )
            """
        },
    )
    assert rules(node) == []


def test_a_proxy_handler_holding_proxies_is_not_an_empty_one(tmp_path):
    """A handler built from something is not the same as one built from nothing."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import os
                import urllib.request

                def opener():
                    return urllib.request.build_opener(urllib.request.ProxyHandler({'https': os.environ['P']}))
            """
        },
    )
    assert rules(node) == ['urllib-proxy']


def test_a_begin_global_resource_end_global_drops_nothing_of_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.pool = ConnectionPool(self.config.dsn)
                        self.session = self._open_session()
                        self.url = self.config.url.rstrip('/')

                    def _open_session(self):
                        return object()

                    def endGlobal(self):
                        self._close()

                    def _close(self):
                        self.session = None
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['global-unclosed']
    assert 'self.pool' in findings[0].message


def test_a_begin_global_without_end_global_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.client = connect_client(self.config.host)
            """
        },
    )
    assert rules(node) == ['global-unclosed']


def test_a_param_read_through_config_in_begin_global_is_refused(tmp_path):
    services = {
        'title': 'Fixture',
        'protocol': 'fixture://',
        'propertyDefinitions': {'fixture.maxEdge': {'type': 'integer', 'default': 640, 'param': True}},
        'properties': ['fixture.maxEdge', {'name': 'model', 'type': 'string'}],
    }
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        self.model = cfg.model
                        self.edge = self.config.maxEdge
                        self.other = cfg.get('maxEdge')
            """
        },
        services,
    )
    assert rules(node) == ['param-in-global', 'param-in-global']


def test_caller_writes_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    caller = None

                    def run(self):
                        self.caller = 'x'
                        self._caller = 'y'
            """
        },
    )
    assert rules(node) == ['caller-write', 'caller-write', 'caller-write']


def test_a_caller_identity_reaching_what_a_node_keeps_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def keys(self, session):
                        owner = self.caller.userId
                        self.store.put(f'{owner}:{session}', 1)
                        self.cache[self.caller.orgId] = session
                        self.last = owner
                        return getattr(self.caller, 'teamId')

                    def raw(self):
                        return (getattr(self, '_caller', None) or {}).get('userId')
            """
        },
    )
    assert rules(node) == ['identity-persist'] * 5


def test_only_the_nodes_own_doors_are_exempt(tmp_path):
    # A client that happens to have a .files attribute is somebody else's storage
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def run(self):
                        self.client.files.write('out.txt', self.caller.userId)
                        self.files.write('out.txt', self.caller.userId)
            """
        },
    )
    assert rules(node) == ['identity-persist']


def test_identity_taint_follows_statement_order(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import debug


                class IInstance:
                    def cleared(self):
                        owner = self.caller.userId
                        debug(owner)
                        owner = 'shared'
                        self.store.put(owner, 1)

                    def still_tainted(self):
                        owner = 'shared'
                        owner = self.caller.userId
                        self.store.put(owner, 2)

                    def in_a_branch(self, flag):
                        owner = 'shared'
                        if flag:
                            owner = self.caller.userId
                        self.store.put(owner, 3)
            """
        },
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    found = [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]
    assert found == [('identity-persist', 'self.store.put(owner, 2)'), ('identity-persist', 'self.store.put(owner, 3)')]


def test_identity_taint_through_a_loop_reaches_a_fixed_point_and_handlers_see_the_try_body(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def rotate(self):
                        a = b = c = 'shared'
                        for _ in range(4):
                            self.store.put(a, 1)
                            a = b
                            b = c
                            c = self.caller.userId

                    def handled(self, risky):
                        owner = 'shared'
                        try:
                            owner = self.caller.userId
                            risky()
                            owner = 'shared'
                        except ValueError:
                            self.store.put(owner, 2)
                            owner = 'shared'
                        self.store.put(owner, 3)
            """
        },
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    found = [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]
    # The fourth pass writes the identity, and the handler can see it; both
    # paths out of the try are clean again, so the last write is not reported
    assert found == [
        ('identity-persist', 'self.store.put(a, 1)'),
        ('identity-persist', 'self.store.put(owner, 2)'),
    ]


def test_identity_taint_breaks_skip_the_loop_else_and_finally_sees_handler_states(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def broke(self, items):
                        for _ in items:
                            owner = self.caller.userId
                            break
                        else:
                            owner = 'shared'
                        self.store.put(owner, 1)

                    def exhausted(self, items):
                        owner = self.caller.userId
                        for _ in items:
                            pass
                        else:
                            owner = 'shared'
                        self.store.put(owner, 2)

                    def handled(self, risky):
                        owner = 'shared'
                        try:
                            risky()
                        except ValueError:
                            owner = self.caller.userId
                            risky()
                            owner = 'shared'
                        finally:
                            self.store.put(owner, 3)
                        self.store.put(owner, 4)
            """
        },
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    found = [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]
    # The break leaves with the identity past the else; an exhausted loop runs
    # its else; the finally can run partway through the handler, the code
    # after the try only after the handler completed
    assert found == [
        ('identity-persist', 'self.store.put(owner, 1)'),
        ('identity-persist', 'self.store.put(owner, 3)'),
    ]


def test_logging_and_the_doors_are_not_identity_sinks(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import debug


                class IInstance:
                    def run(self, value):
                        who = self.caller.userId
                        debug(f'call from {who}')
                        self.debug(str(who))
                        if who == 'admin':
                            self.state.put('fixture.last', value)
                        with self.state.lock('fixture.series'):
                            self.files.write('out.txt', who.encode())
                        level = self.caller.traceLevel
                        return level
            """
        },
    )
    assert LINT.lint_node(node) == []


def test_gc_inspect_stack_and_sys_modules_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import gc
                import inspect
                import sys

                def peek():
                    frames = inspect.stack()
                    other = sys.modules.get('nodes.other')
                    return frames, other, gc
            """
        },
    )
    assert rules(node) == ['introspection', 'introspection', 'introspection']


# =============================================================================
# Edges of each rule (review of PR #3392)
# =============================================================================


def test_jsonc_trailing_commas_go_but_commas_inside_strings_stay(tmp_path):
    node = write_node(tmp_path, {'IGlobal.py': 'X = 1\n'})
    (node / 'services.json').write_text(
        '{\n'
        '  // a comment\n'
        '  "propertyDefinitions": {"fixture.edge,}": {"type": "integer", "param": true,},},\n'
        '  "properties": ["fixture.edge,}",],\n'
        '}\n',
        encoding='utf-8',
    )
    assert LINT.param_names(node) == {'edge,}'}


def test_config_taint_crosses_a_branch_assignment(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from functools import lru_cache

                @lru_cache(maxsize=8)
                def _client(address):
                    return object()

                class IGlobal:
                    def beginGlobal(self):
                        host = 'localhost'
                        if self.enabled:
                            host = self.config.host
                        address = host
                        self.handle = _client(address)

                    def endGlobal(self):
                        self.handle = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_resource_built_twice_is_reported_at_its_earliest_line(tmp_path):
    source = """
        class IGlobal:
            def _first(self):
                self.client = connect_client(1)

            def _second(self):
                self.client = connect_client(2)

            def beginGlobal(self):
                self._second()
                self._first()
    """
    node = write_node(tmp_path, {'IGlobal.py': source})
    findings = LINT.lint_node(node)
    lines = (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()
    first = next(i for i, line in enumerate(lines, 1) if 'connect_client(1)' in line)
    assert [(f.rule, f.line) for f in findings] == [('global-unclosed', first)]


def test_a_chained_module_cache_write_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENTS = {}

                def remember(host, client):
                    local = {}
                    _CLIENTS[host] = local[host] = client
                    return local
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_parameter_or_local_named_like_a_module_container_is_not_the_module(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENTS = {}

                def remember(_CLIENTS, key):
                    _CLIENTS[key] = 1

                def outer():
                    _CLIENTS = {}

                    def inner(key):
                        _CLIENTS[key] = 1

                    return inner
            """
        },
    )
    assert rules(node) == []


def test_an_annotated_bag_write_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'chat.py': """
                class Chat:
                    def __init__(self, bag):
                        bag['chat']: object = self
            """
        },
    )
    assert rules(node) == ['bag-write']


def test_unpacked_class_level_mutables_are_refused_one_by_one(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    rows, seen, name = [], {}, ''
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['class-mutable', 'class-mutable']
    assert {f.message.split(' ')[0] for f in findings} == {'IInstance.rows', 'IInstance.seen'}


def test_an_annotated_resource_end_global_never_drops_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    client: object

                    def beginGlobal(self):
                        self.client: Client = Client(self.config.host)
            """
        },
    )
    assert rules(node) == ['global-unclosed']


def test_cleanup_in_an_uncalled_nested_function_does_not_count(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.client = Client(self.config.host)

                    def endGlobal(self):
                        def later():
                            self.client.close()

                        return later
            """
        },
    )
    assert rules(node) == ['global-unclosed']


def test_a_config_alias_ends_at_its_reassignment(tmp_path):
    services = {
        'title': 'Fixture',
        'protocol': 'fixture://',
        'properties': [{'name': 'maxEdge', 'type': 'integer', 'param': True}],
    }
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        self.a = cfg.maxEdge
                        cfg = {'maxEdge': 640}
                        self.b = cfg.get('maxEdge')
            """
        },
        services,
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['param-in-global']
    assert 'self.a' in (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()[findings[0].line - 1]


def test_caller_writes_are_found_inside_unpacking_and_annotations_are_not_writes(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    caller: object

                    def run(self, values):
                        self.caller: object
                        self.caller, self.name = values
            """
        },
    )
    assert rules(node) == ['caller-write']


def test_sys_modules_of_the_module_itself_is_allowed(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import sys

                def me():
                    return sys.modules[__name__], sys.modules.get(__name__)
            """
        },
    )
    assert rules(node) == []


def test_a_glb_write_is_not_a_read_but_an_augmented_one_is(tmp_path):
    node = write_node(
        tmp_path,
        {
            'helper.py': """
                def stamp(payload, value):
                    payload.glb = value
                    del payload.pipeType
                    payload.glb += 1
            """
        },
    )
    assert rules(node) == ['glb-pipetype']


def test_an_explicit_global_overrides_an_enclosing_binding(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENTS = {}

                def outer():
                    _CLIENTS = {}

                    def inner(key, client):
                        global _CLIENTS
                        _CLIENTS[key] = client

                    return _CLIENTS, inner
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_cleanup_in_a_local_function_end_global_calls_counts(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.client = Client(self.config.host)

                    def endGlobal(self):
                        def close_client():
                            self.client.close()
                            self.client = None

                        close_client()
            """
        },
    )
    assert rules(node) == []


def test_a_config_alias_on_either_branch_survives_the_join(tmp_path):
    services = {
        'title': 'Fixture',
        'protocol': 'fixture://',
        'properties': [{'name': 'maxEdge', 'type': 'integer', 'param': True}],
    }
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        if self.enabled:
                            cfg = self.config
                        else:
                            cfg = {}
                        self.edge = cfg.get('maxEdge')
                        cfg = {}
                        self.other = cfg.get('maxEdge')
            """
        },
        services,
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['param-in-global']
    assert 'self.edge' in (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()[findings[0].line - 1]


_MAX_EDGE_PARAM = {
    'title': 'Fixture',
    'protocol': 'fixture://',
    'properties': [{'name': 'maxEdge', 'type': 'integer', 'param': True}],
}


def _param_reads(tmp_path, body):
    """Lint a beginGlobal body against a schema whose maxEdge is a param; return the flagged source lines."""
    source = 'class IGlobal:\n    def beginGlobal(self):\n' + ''.join(f'        {line}\n' for line in body)
    node = write_node(tmp_path, {'IGlobal.py': source}, _MAX_EDGE_PARAM)
    lines = (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()
    return [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]


def test_a_while_condition_sees_the_alias_its_body_carries_back(tmp_path):
    assert _param_reads(
        tmp_path,
        ['cfg = {}', "while cfg.get('maxEdge', 0) == 0:", '    cfg = self.config'],
    ) == [('param-in-global', "while cfg.get('maxEdge', 0) == 0:")]


def test_a_while_condition_on_a_local_dict_stays_clean(tmp_path):
    assert (
        _param_reads(
            tmp_path,
            ['cfg = {}', "while cfg.get('maxEdge', 0) == 0:", "    cfg = {'maxEdge': 1}"],
        )
        == []
    )


def test_an_exception_handler_sees_an_alias_from_inside_the_try(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg = {}',
            'try:',
            '    cfg = self.config',
            '    self.prepare()',
            '    cfg = {}',
            'except RuntimeError:',
            "    self.edge = cfg.get('maxEdge')",
            "self.after = cfg.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')"), ('param-in-global', "self.after = cfg.get('maxEdge')")]


def test_an_exception_leaving_through_finally_carries_the_state_finally_left(tmp_path):
    # The inner finally rebinds cfg before the exception reaches the outer handler: no alias there
    assert (
        _param_reads(
            tmp_path,
            [
                'cfg = {}',
                'try:',
                '    try:',
                '        cfg = self.config',
                '        self.prepare()',
                '    finally:',
                '        cfg = {}',
                'except RuntimeError:',
                "    self.edge = cfg.get('maxEdge')",
            ],
        )
        == []
    )


def test_an_exception_leaving_through_a_finally_that_keeps_the_alias_still_carries_it(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg = {}',
            'try:',
            '    try:',
            '        cfg = self.config',
            '        self.prepare()',
            '    finally:',
            '        self.cleanup()',
            'except RuntimeError:',
            "    self.edge = cfg.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')")]


def test_the_successful_path_still_applies_the_final_rebinding(tmp_path):
    assert (
        _param_reads(
            tmp_path,
            [
                'try:',
                '    cfg = self.config',
                '    cfg = {}',
                'except RuntimeError:',
                '    raise',
                'else:',
                "    self.edge = cfg.get('maxEdge')",
            ],
        )
        == []
    )


def test_a_finally_block_sees_an_alias_an_exception_leaves(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg = {}',
            'try:',
            '    cfg = self.config',
            '    if self.enabled:',
            '        raise RuntimeError()',
            '    cfg = {}',
            'finally:',
            "    self.edge = cfg.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')")]


def test_an_exceptional_state_creates_no_finding_after_the_try(tmp_path):
    # Leaving by exception never reaches the next statement: only the normal exit (cfg = {}) flows on
    assert (
        _param_reads(
            tmp_path,
            [
                'cfg = {}',
                'try:',
                '    cfg = self.config',
                '    if self.enabled:',
                '        raise RuntimeError()',
                '    cfg = {}',
                'finally:',
                '    self.done = True',
                "self.after = cfg.get('maxEdge')",
            ],
        )
        == []
    )


def test_an_annotated_alias_is_an_alias_and_a_bare_annotation_is_not(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg: object = self.config',
            "self.edge = cfg.get('maxEdge')",
            "other = {'maxEdge': 1}",
            'other: object',
            "self.other = other.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')")]


def test_a_handler_type_is_read_with_the_alias_in_effect(tmp_path):
    """An except clause's type runs where it stands: a param read through an alias in it is refused."""
    assert _param_reads(
        tmp_path,
        [
            'cfg = self.config',
            'try:',
            '    self.prepare()',
            "except cfg.get('maxEdge', OSError):",
            '    pass',
        ],
    ) == [('param-in-global', "except cfg.get('maxEdge', OSError):")]


@pytest.mark.parametrize('argv', [['--all'], ['no-such-node-dir'], ['--all', 'no-such-root']])
def test_the_cli_refuses_what_it_cannot_lint(monkeypatch, argv):
    monkeypatch.setattr(LINT.sys, 'argv', ['lint-node-code.py', *argv])
    with pytest.raises(SystemExit) as stopped:
        LINT.main()
    assert stopped.value.code == 2


# =============================================================================
# The flush hook: named flush, releasing nothing; close releases without raising
# =============================================================================


def _flagged(node: Path, name: str = 'IInstance.py') -> list:
    """Return ``(rule, source line)`` for each finding in one file of a fixture node."""
    lines = (node / name).read_text(encoding='utf-8').splitlines()
    return [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]


def test_a_closing_hook_on_an_instance_class_is_refused(tmp_path):
    """The flush hook under its older name is refused on a node's instance class, by name or by base."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                class Shared(IInstanceBase):
                    def closing(self):
                        pass

                class IInstance(Shared):
                    def closing(self):
                        pass

                class Helper:
                    def closing(self):
                        pass
            """
        },
    )
    # Both instance classes (one only by its base) are refused, each by name; a class of another kind is not a node hook
    assert [(f.rule, f.message.split(':')[0]) for f in LINT.lint_node(node)] == [
        ('closing-hook', 'Shared.closing'),
        ('closing-hook', 'IInstance.closing'),
    ]


def test_a_release_inside_flush_is_refused(tmp_path):
    """Every kind of release the rule names is refused inside flush, one finding each."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import os
                import shutil
                from shutil import rmtree

                class IInstance:
                    def flush(self):
                        self.handle.close()
                        self.client.disconnect()
                        self.worker.stop()
                        self.proc.kill()
                        self.lock.release()
                        self.path.unlink()
                        self.scratch.cleanup()
                        os.remove(self.tmp)
                        shutil.rmtree(self.folder)
                        rmtree(self.folder)
                        del self.client
            """
        },
    )
    assert [rule for rule, _ in _flagged(node)] == ['flush-release'] * 11


def test_a_release_in_a_method_flush_calls_is_refused(tmp_path):
    """A release in a method flush reaches through self.<m>() is refused; one flush never calls is not."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def flush(self):
                        self._emit()
                        self._discard()

                    def _emit(self):
                        self.instance.writeText(self.text)

                    def _discard(self):
                        self.tmp_file.close()

                    def _unreached(self):
                        self.other.close()
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.message.split(':')[0]) for f in findings] == [
        ('flush-release', '.close() in _discard, which flush calls')
    ]


def test_a_release_in_flush_with_a_reason_on_its_line_is_allowed(tmp_path):
    """The flush-release-ok marker exempts its own line only."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def flush(self):
                        probe = open(self.path, 'rb')
                        self.instance.writeText(probe.read())
                        probe.close()  # flush-release-ok: a file this flush opened and read, never held
                        self.handle.close()
            """
        },
    )
    assert _flagged(node) == [('flush-release', 'self.handle.close()')]


def test_the_flush_release_marker_counts_only_in_a_comment_with_a_reason(tmp_path):
    """The marker exempts a release only from its line's comment, and only with a reason after it."""
    # Refused: a marker with no reason, and one inside a string; exempt: a marker later in a comment
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def flush(self):
                        self.handle.close()  # flush-release-ok:
                        self.proc.kill('# flush-release-ok: a string, not a comment')
                        self.lock.release()  # noqa: E501  # flush-release-ok: a lock this flush took itself
            """
        },
    )
    assert _flagged(node) == [
        ('flush-release', 'self.handle.close()  # flush-release-ok:'),
        ('flush-release', "self.proc.kill('# flush-release-ok: a string, not a comment')"),
    ]


def test_releases_in_close_and_container_writes_in_flush_are_clean(tmp_path):
    """Guarded releases in close pass, and a list's remove or a set's discard in flush is no release."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import os

                class IInstance:
                    def flush(self):
                        pending, self.pending = self.pending, []
                        pending.remove(None)
                        self.seen.discard('x')
                        self.instance.writeAnswers(pending)

                    def close(self):
                        try:
                            self.handle.close()
                        except OSError as e:
                            warning(f'could not close: {e}')
                        try:
                            os.remove(self.tmp)
                        except OSError as e:
                            warning(f'could not delete: {e}')
                        del self.handle
            """
        },
    )
    assert LINT.lint_node(node) == []


def test_an_unguarded_release_in_close_is_refused(tmp_path):
    """A release close runs outside try/except is refused, in close or in a method it calls."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        self.handle.close()
                        if self.proc:
                            self._stop()
                        try:
                            self._drop()
                        except OSError as e:
                            warning(str(e))
                            self.tmp.unlink()
                        finally:
                            self.lock.release()

                    def _stop(self):
                        self.proc.kill()

                    def _drop(self):
                        self.folder.cleanup()
            """
        },
    )
    # The guarded try body (and _drop, which only it calls) is fine; its handler and finally are not guarded
    assert _flagged(node) == [
        ('close-unguarded', 'self.handle.close()'),
        ('close-unguarded', 'self.tmp.unlink()'),
        ('close-unguarded', 'self.lock.release()'),
        ('close-unguarded', 'self.proc.kill()'),
    ]


def test_a_definition_in_close_is_refused_and_not_followed(tmp_path):
    """A function, lambda or class defined in close, or in a method close calls, is refused; close-unguarded does not look inside it."""
    # unused's default releases as close defines it, drop and the lambda release when called: each is
    # refused where it is defined and none of their releases is followed. flush may define a local function
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        def drop():
                            self.handle.close()

                        def unused(result=self.cache.close()):
                            pass

                        later = lambda: self.other.close()
                        drop()
                        later()
                        self._sweep()

                    def _sweep(self):
                        class Sweeper:
                            pass

                    def flush(self):
                        def emit():
                            self.instance.writeText('x')

                        emit()
            """
        },
    )
    assert _flagged(node) == [
        ('unsupported-construct', 'def drop():'),
        ('unsupported-construct', 'def unused(result=self.cache.close()):'),
        ('unsupported-construct', 'later = lambda: self.other.close()'),
        ('unsupported-construct', 'class Sweeper:'),
    ]


def test_a_try_whose_handlers_let_a_release_fail_guards_nothing(tmp_path):
    """A handler naming only exceptions no release raises, or one that raises, leaves its try body unguarded."""
    # Two refused (ValueError lets OSError through; a re-raise lets everything through) and two
    # guarded (a tuple with OSError in it; a library's own error, which no static check can rule out)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            pass
                        try:
                            self.proc.kill()
                        except OSError:
                            raise
                        try:
                            self.tmp.unlink()
                        except (KeyError, OSError) as e:
                            warning(str(e))
                        try:
                            self.client.close()
                        except client_errors.ClientError:
                            pass
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()'), ('close-unguarded', 'self.proc.kill()')]


def test_a_raising_handler_ahead_of_a_containing_one_leaves_its_try_body_unguarded(tmp_path):
    """The first handler a release's failure may enter decides; a handler it never enters does not."""
    # Refused: an OSError enters the re-raising handler before the one that would contain it.
    # Guarded: a ValueError handler never receives a release's failure, so the next handler decides
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except OSError:
                            raise
                        except Exception:
                            pass
                        try:
                            self.proc.kill()
                        except ValueError:
                            raise
                        except Exception as e:
                            warning(str(e))
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()')]


def test_a_qualified_exception_spelled_like_a_builtin_guards_nothing(tmp_path):
    """A library's own ValueError cannot be told from the built-in, so a try whose handlers reach one guards nothing."""
    # Refused: a qualified handler reached first, re-raising or not. Guarded: a handler ahead of it
    # decides, so it is never reached
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except client_errors.ValueError:
                            raise
                        except Exception:
                            pass
                        try:
                            self.proc.kill()
                        except client_errors.KeyError:
                            pass
                        try:
                            self.tmp.unlink()
                        except Exception:
                            pass
                        except client_errors.ValueError:
                            raise
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()'), ('close-unguarded', 'self.proc.kill()')]


def test_a_handler_that_names_a_failure_type_guards_whatever_else_it_names(tmp_path):
    """R97: a handler naming OSError decides, and one that may be a library's ValueError and raises nothing passes on."""
    # Guarded both: OSError makes the first handler a guard however client_errors.ValueError resolves; in the
    # second try the qualified handler contains the failure or passes it to the handler catching Exception
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except (OSError, client_errors.ValueError):
                            pass
                        try:
                            self.proc.kill()
                        except client_errors.ValueError:
                            pass
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == []


def test_an_imported_name_spelled_like_a_builtin_may_be_a_librarys_own_exception(tmp_path):
    """R97: ``from client_errors import ValueError`` re-raised lets a release's failure out, as the qualified name does."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from client_errors import ValueError

                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            raise
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()')]


def test_a_name_imported_from_builtins_is_still_the_builtin(tmp_path):
    """CodeRabbit on #3606: ``from builtins import ValueError`` names the built-in, so the handler after it guards."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from builtins import ValueError

                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            raise
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == []


def test_an_import_in_another_function_does_not_bind_a_handlers_name(tmp_path):
    """CodeRabbit on #3606: ``from client_errors import ValueError`` in a helper leaves close's ValueError the built-in."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                def helper():
                    from client_errors import ValueError
                    return ValueError

                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            raise
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == []


def test_a_match_statement_is_refused_and_not_followed(tmp_path):
    """A match anywhere in node code is one finding of its own, and the rules that follow statements do not look inside it."""
    # The param read through cfg in beginGlobal's case and the release in close's case are not followed
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        match self.mode:
                            case 'fast':
                                self.edge = cfg.get('maxEdge')

                class IInstance:
                    def close(self):
                        match self.mode:
                            case _:
                                self.handle.close()

                    def describe(self):
                        match self.mode:
                            case _:
                                return 'mode'
            """
        },
        _MAX_EDGE_PARAM,
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    matches = [number for number, line in enumerate(lines, start=1) if line.strip() == 'match self.mode:']
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('unsupported-construct', number) for number in matches]
    assert all('use if/elif' in f.message for f in findings)


@pytest.mark.skipif(sys.version_info < (3, 11), reason='except* needs Python 3.11')
def test_a_try_with_except_star_is_refused_and_not_followed(tmp_path):
    """A try with except* is one finding of its own; close-unguarded does not look inside it."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except* OSError:
                            pass
            """
        },
    )
    findings = LINT.lint_node(node)
    assert _flagged(node) == [('unsupported-construct', 'try:')]
    assert 'use except' in findings[0].message


def test_a_release_in_a_handler_type_is_refused(tmp_path):
    """A handler's type is evaluated outside its try's guard: a release in a method it calls is refused."""
    # The try body stays guarded: a type computed at run time may catch anything, and the handler raises nothing
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.tmp.unlink()
                        except self._failures() as e:
                            warning(str(e))

                    def _failures(self):
                        self.lock.release()
                        return OSError
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.lock.release()')]


# =============================================================================
# state-key
# =============================================================================


def test_a_state_key_without_the_nodes_provider_is_refused(tmp_path):
    # The fixture's provider is "fixture" (its protocol, fixture://)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                _KEY = 'sessions'

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        self.state.put('window', [text])
                        self.state.get(_KEY)
                        with self.state.lock(f'series:{text}'):
                            pass
                        self.state.at('@team').incr('count')
                        self.state.delete(key='fixturex.y')
                        self.state.get('other' + text)
            """
        },
    )
    assert rules(node) == ['state-key'] * 6


def test_a_key_named_by_the_provider_passes_and_a_run_time_key_is_not_checked(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                _KEY = 'fixture.sessions'

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        key = text.upper()
                        self.state.put('fixture.window', [text])
                        self.state.get(_KEY)
                        with self.state.at('@org').lock(f'fixture.series:{text}'):
                            pass
                        self.state.incr(f'{text}.count')
                        self.state.get(key)
                        self.state.get('fix' + text)
                        self.store.state.get('window')
                        self.files.read('window')
            """
        },
    )
    assert LINT.lint_node(node) == []


def test_a_local_name_is_not_the_module_constant_it_shadows(tmp_path):
    """A parameter or local named like a module constant is its own run-time value; the constant is still checked."""
    # One module constant, KEY, read through a parameter, a local, a nested function's
    # enclosing binding, and once as the module's own (the one finding)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'

                class IInstance(IInstanceBase):
                    def run(self, KEY):
                        self.state.get(KEY)

                    def rebound(self, text):
                        KEY = 'fixture.' + text
                        self.state.put(KEY, 1)

                    def nested(self, KEY):
                        def inner():
                            return self.state.get(KEY)
                        return inner()

                    def module_constant(self):
                        self.state.get(KEY)
            """
        },
    )
    # The one finding is the read inside module_constant, on the line after its def
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    module_read = lines.index('    def module_constant(self):') + 2
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('state-key', module_read)]
    assert 'legacy' in str(findings[0])


def test_a_comprehension_target_does_not_rebind_the_module_constant(tmp_path):
    """A comprehension's target binds only inside it: the module constant of that name is still checked outside it."""
    # A module-level and a function-level comprehension both name their target KEY; the read after
    # them is the module's 'legacy' (the one finding)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'
                LABELS = [KEY for KEY in ('label',)]

                class IInstance(IInstanceBase):
                    def run(self):
                        names = [KEY.upper() for KEY in LABELS]
                        self.state.get(KEY)
            """
        },
    )
    findings = LINT.lint_node(node)
    assert _flagged(node) == [('state-key', 'self.state.get(KEY)')]
    assert '"legacy"' in findings[0].message


def test_a_comprehension_target_read_inside_it_is_its_own_value(tmp_path):
    """R97: inside the comprehension KEY is its loop variable, known only at run time, never the module's 'legacy'."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'

                class IInstance(IInstanceBase):
                    def run(self):
                        return [self.state.get(KEY) for KEY in ('fixture.a', 'fixture.b')]
            """
        },
    )
    assert _flagged(node) == []


def test_a_subscript_comprehension_target_still_writes_the_module_container(tmp_path):
    """CodeRabbit on #3606: ``for _CLIENTS[0] in ...`` reads the module's _CLIENTS and writes into it."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = [0]

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.sizes = [_CLIENTS.append(1) for _CLIENTS[0] in (2, 3)]

                    def endGlobal(self):
                        self.sizes = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_comprehension_target_expression_runs_in_the_comprehension(tmp_path):
    """CodeRabbit on #3606: a later target's ``_CLIENTS.setdefault`` is the comprehension's own dict, not the module's."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = []

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.seen = [
                            _CLIENTS
                            for _CLIENTS in ({},)
                            for _CLIENTS[_CLIENTS.setdefault('seen', 0)] in (2,)
                        ]

                    def endGlobal(self):
                        self.seen = None
            """
        },
    )
    assert rules(node) == []


def test_a_comprehension_target_spelled_like_a_module_container_is_not_the_container(tmp_path):
    """R97: a write to a comprehension's own loop variable is no write to the module's container of that name."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = []

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.sizes = [_CLIENTS.append(1) for _CLIENTS in ([], [])]

                    def endGlobal(self):
                        self.sizes = None
            """
        },
    )
    assert rules(node) == []


def test_a_module_constant_rebound_at_run_time_is_not_checked_at_its_old_literal(tmp_path):
    """A module name bound to a literal, then to anything else, is a run-time key; the last literal binding wins."""
    # Three names rebound to run-time values (a call, an unpacking, an augmented assignment) pass;
    # one rebound to another literal is checked at that literal (the one finding)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'
                KEY = make_key()
                OTHER = 'legacy'
                OTHER, SPARE = make_pair()
                COUNT = 'legacy'
                COUNT += suffix()
                LAST = 'fixture.first'
                LAST = 'stale'

                class IInstance(IInstanceBase):
                    def run(self):
                        self.state.get(KEY)
                        self.state.get(OTHER)
                        self.state.get(COUNT)
                        self.state.get(LAST)
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['state-key'] and '"stale"' in findings[0].message


def test_a_bare_module_annotation_keeps_the_constant_it_annotates(tmp_path):
    """An annotation without a value assigns nothing, so its name keeps its literal; one with a value rebinds it."""
    # KEY keeps 'legacy' through its bare annotation (the one finding); OTHER is rebound at run time
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'
                KEY: str
                OTHER = 'legacy'
                OTHER: str = make_key()

                class IInstance(IInstanceBase):
                    def run(self):
                        self.state.get(KEY)
                        self.state.get(OTHER)
            """
        },
    )
    assert _flagged(node) == [('state-key', 'self.state.get(KEY)')]


def test_a_key_known_whole_from_its_pieces_is_checked_whole(tmp_path):
    """A concatenation or an f-string of known pieces, in a call or in a module constant, is checked as the whole key it spells."""
    # Refused: fixturex.y spelled three ways. Passing: fixture.y spelled the same ways, and two keys
    # whose known start, fixture, a run-time piece can still complete with the dot
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                _BASE = 'fixture'
                _WRONG = _BASE + 'x.y'
                _RIGHT = f'{_BASE}.y'

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        self.state.get('fix' + 'turex.y')
                        self.state.get(f'{_BASE}x.y')
                        self.state.get(_WRONG)
                        self.state.get('fix' + 'ture.y')
                        self.state.get(f'{_BASE}.y')
                        self.state.get(_RIGHT)
                        self.state.get('fix' + 'ture' + text)
                        self.state.get(f'{_BASE}{text}')
            """
        },
    )
    assert _flagged(node) == [
        ('state-key', "self.state.get('fix' + 'turex.y')"),
        ('state-key', "self.state.get(f'{_BASE}x.y')"),
        ('state-key', 'self.state.get(_WRONG)'),
    ]


def test_an_empty_key_known_whole_is_refused(tmp_path):
    """The empty key names no provider, so it is refused; a key that only starts empty is built at run time."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        self.state.get('')
                        self.state.put('' + text, 1)
                        self.state.incr(f'{text}')
            """
        },
    )
    assert _flagged(node) == [('state-key', "self.state.get('')")]


def test_each_provider_a_package_declares_may_name_its_keys(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def writeText(self, text):
                        self.state.put('fixture.a', 1)
                        self.state.put('second.b', 2)
                        self.state.put('third.c', 3)
            """
        },
    )
    (node / 'services.second.json').write_text(
        json.dumps({'title': 'Second', 'protocol': 'second://', 'properties': []}), encoding='utf-8'
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['state-key']
    assert '"third.c"' in findings[0].message and 'fixture. or second.' in findings[0].message


# =============================================================================
# What the lint accepts
# =============================================================================


def test_a_conforming_node_is_clean(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import threading

                from rocketlib import IGlobalBase, debug

                from ai.common.models import Detector

                _MODES = {'fast': 1, 'slow': 2}
                _LOCK = threading.Lock()

                class IGlobal(IGlobalBase):
                    provider: str = ''

                    def beginGlobal(self):
                        self.provider = self.config.node.provider
                        self.mode = _MODES[self.config.mode]
                        self.client = Client(self.config.host)
                        self.model = Detector(backend=self.config.model)
                        debug('ready')

                    def endGlobal(self):
                        self.client.close()
                        self.client = None
                        self.model = None
            """,
            'IInstance.py': """
                from rocketlib import IInstanceBase

                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        self.rows = []

                    def writeText(self, text):
                        self.rows.append(text[: self.settings.maxEdge])
            """,
        },
    )
    assert LINT.lint_node(node) == []


# =============================================================================
# model-load and other-node-import (R27)
# =============================================================================


def test_a_model_library_imported_in_node_code_is_refused(tmp_path):
    """Every way of importing one: a statement, a from-import, importlib and __import__, at module scope or in a function."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import importlib
                import torch
                from transformers import AutoModel

                def build():
                    import mediapipe.tasks
                    kokoro = importlib.import_module('kokoro')
                    return __import__('easyocr'), kokoro
            """
        },
    )
    assert rules(node) == ['model-load'] * 5


def test_from_pretrained_is_refused_except_on_an_ai_common_models_facade(tmp_path):
    """A facade's from_pretrained (CLIPModel) is the model library's door; anything else's loads the model here."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from ai.common.models import CLIPModel
                from some_library import Model

                def build(name, loader):
                    clip = CLIPModel.from_pretrained(name, output_spec=[])
                    other = Model.from_pretrained(name)
                    nested = loader.models.Encoder.from_pretrained(name)
                    return clip, other, nested
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('model-load', 7), ('model-load', 8)]


def test_a_tensor_free_library_and_a_facade_are_not_model_loads(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import numpy
                from ai.common.models import Detector, Kokoro

                def build():
                    return Detector(backend='rtdetr'), Kokoro('a'), numpy.zeros(1)
            """
        },
    )
    assert rules(node) == []


def test_another_nodes_code_is_refused_and_nodes_core_and_the_own_package_are_not(tmp_path):
    """embedding_video once imported embedding_image's class; shared code lives in nodes.core or ai.common."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import nodes.other_node.helpers
                from nodes.embedding_image.embedding import Embedding
                from nodes.core.gcp_auth import get_gcp_credentials
                from nodes.fixture_node.mode import is_local
                from .mode import LOCAL
                from ..embedding_image import embedding
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [
        ('other-node-import', 2),
        ('other-node-import', 3),
        ('other-node-import', 7),
    ]


def test_an_alias_of_import_module_imports_by_name_too(tmp_path):
    """CodeRabbit on #3628: `from importlib import import_module as load_module` loads a model as import_module does."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from importlib import import_module as load_module

                def build():
                    return load_module('kokoro')
            """
        },
    )
    assert rules(node) == ['model-load']


def test_a_facade_exempts_only_the_calls_that_see_its_binding(tmp_path):
    """CodeRabbit on #3628: a facade imported in one function does not exempt the module's own binding of that name."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from some_library import Model

                def first():
                    from ai.common.models import CLIPModel as Model
                    return Model.from_pretrained('a')

                def second():
                    return Model.from_pretrained('b')
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('model-load', 9)]


def test_a_facade_reached_through_the_models_module_is_not_a_model_load(tmp_path):
    """CodeRabbit on #3628: `models.CLIPModel.from_pretrained` through `import ai.common.models as models` is a facade's."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import ai.common.models as models
                import ai.common.models
                from ai.common import models as common_models

                def build(name):
                    a = models.CLIPModel.from_pretrained(name)
                    b = ai.common.models.CLIPModel.from_pretrained(name)
                    c = common_models.ViTModel.from_pretrained(name)
                    d = ai.other.Model.from_pretrained(name)
                    return a, b, c, d
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('model-load', 10)]


def test_a_node_imported_by_name_from_nodes_is_another_nodes_code(tmp_path):
    """CodeRabbit on #3628: `from nodes import embedding_image` names the node in what it imports."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from nodes import embedding_image
                from nodes import core, fixture_node
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('other-node-import', 2)]


# =============================================================================
# The catalog
# =============================================================================


#: Nodes that still key what they keep by the caller's identity, each with the
#: one finding its move to self.state removes (plan 12; the stateful-node PRs
#: after C.26). A node leaves this table in the PR that moves it: the test
#: below fails as soon as the finding is gone and the entry is not.
IDENTITY_PERSISTERS: dict = {}

#: Test-only nodes that break a rule ON PURPOSE, each with the findings it
#: exists to make: the doors probe writes into its own caller, and forges the
#: caller of a sub-pipe it opens, so the rung test can show the runtime refuses
#: (or only mislabels) what this lint refuses at build time. An entry never
#: shrinks by a fix; it changes only when the probe's attempts do.
BOUNDARY_PROBES = {
    'test_doors': ['test_doors/IInstance.py: caller-write', 'test_doors/IInstance.py: caller-write'],
}

#: Nodes whose state keys do not yet start with their provider, each with the
#: findings renaming its keys removes (one pool of keys per scope: a key is
#: named <provider>.<key>). A node leaves this table in the change that
#: renames its keys: the test below fails as soon as a finding is gone and its
#: entry is not.
STATE_KEY_UNPREFIXED: dict = {}


#: Nodes whose ``requests`` session carries its own copy of the refusing cookie policy instead of
#: being built by ``ai.common.utils.no_cookie_session``. Each keeps no cookie between calls, and
#: each still keeps one through a redirect, which the helper's session does not: ``requests``
#: prepares every request with a store of its own under the default policy. A node leaves this
#: table in the change that moves it to the helper, and the test below fails as soon as a finding
#: is gone and its entry is not.
#:
#: All seven left it together, which is what empty means here: every ``requests.Session`` a node
#: BUILDS is the helper's now, so a new entry would be a new node taking the old shape. It says
#: nothing about the session ``requests`` builds for itself when a node calls ``requests.request``
#: or ``requests.get`` with no session at all -- that one takes the environment and the default
#: cookie policy, and the rule does not read it yet.
SESSIONS_WITH_THEIR_OWN_POLICY: dict = {}


@pytest.mark.parametrize('node', LINT.node_dirs(NODES_ROOT), ids=lambda p: p.name)
def test_every_catalog_node_is_clean(node):
    findings = LINT.lint_node(node)
    expected = (
        IDENTITY_PERSISTERS.get(node.name, [])
        + BOUNDARY_PROBES.get(node.name, [])
        + STATE_KEY_UNPREFIXED.get(node.name, [])
        + SESSIONS_WITH_THEIR_OWN_POLICY.get(node.name, [])
    )
    assert [f'{f.path}: {f.rule}' for f in findings] == expected, '\n'.join(str(f) for f in findings)
