# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""Unit tests for ai.egress.rules: a type's allow and deny rules, the shared qdrant type's own, and the paths no rule is tried on."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from ai.egress.rules import RuleSet, parse_rules, path_ambiguity, scopes_alternation, target_refusal, usable_target

GET, POST, PUT, DELETE = 'GET', 'POST', 'PUT', 'DELETE'

#: The shared credential types, the file the engine parses: the qdrant rules tested here are its own.
SHARED_TYPES = Path(__file__).resolve().parents[5] / 'nodes' / 'src' / 'nodes' / 'core' / 'services.credentials.json'


def _headers(**values):
    """Every value a request carries for a header, by lowercase name (``x_mode`` for ``x-mode``)."""
    table = {
        name.replace('_', '-'): list(found) if isinstance(found, list) else [found] for name, found in values.items()
    }
    return lambda name: table.get(name, [])


def _rules(allow=None, deny=(), scoped=False):
    """A type's rules from their declared form."""
    return RuleSet(
        parse_rules(allow, 'allow', allow=True) if allow is not None else None,
        parse_rules(list(deny), 'deny', allow=False),
        scoped,
    )


def _permits(rules, method, path, targets=(), headers=None):
    return rules.matcher(targets).permits(method, path, headers or _headers())


def _shared_rules(name):
    """
    A shared type's rules, read from the file the engine parses.

    The file's comments are whole lines starting with ``//``, which are
    dropped; a comment anywhere else makes ``json.loads`` fail loudly rather
    than be misread. A field at ``<type>.scopes`` makes the type one with scopes.
    """
    lines = SHARED_TYPES.read_text(encoding='utf-8').splitlines()
    shared = json.loads('\n'.join(line for line in lines if not line.lstrip().startswith('//')))
    schema = shared['credentials'][name]
    return _rules(schema.get('allow'), schema.get('deny', ()), scoped=f'{name}.scopes' in schema['properties'])


QDRANT = _shared_rules('qdrant')


# ==== Allow, deny, scopes ===============================================================


def test_a_type_with_no_rules_and_no_scopes_lets_every_request_through():
    rules = _rules()
    assert not rules.enforced
    assert _permits(rules, DELETE, '/anything/at/all')


def test_a_type_with_scopes_and_no_allow_list_allows_nothing():
    rules = _rules(scoped=True)
    assert rules.enforced
    assert not _permits(rules, GET, '/collections/docs', targets=('docs',))


def test_with_an_allow_list_a_request_must_match_one_of_its_rules():
    rules = _rules(allow=[{'url': '^/v1/chat/', 'method': 'POST'}, {'url': '^/v1/models$', 'method': ['GET', 'HEAD']}])
    assert _permits(rules, POST, '/v1/chat/completions')
    assert _permits(rules, 'HEAD', '/v1/models')
    assert not _permits(rules, GET, '/v1/chat/completions')
    assert not _permits(rules, GET, '/v1/files')


def test_deny_wins_over_allow():
    rules = _rules(
        allow=[{'url': '^/collections/($scopes)(/|$)'}],
        deny=[{'url': '^/collections/[^/]+/?$', 'method': 'DELETE'}],
        scoped=True,
    )
    assert _permits(rules, GET, '/collections/docs', targets=('docs',))
    assert not _permits(rules, DELETE, '/collections/docs', targets=('docs',))
    assert _permits(rules, DELETE, '/collections/docs/points', targets=('docs',))


def test_a_deny_list_alone_leaves_everything_else_allowed():
    rules = _rules(deny=[{'url': '^/admin(/|$)'}])
    assert _permits(rules, GET, '/v1/models')
    assert not _permits(rules, GET, '/admin/keys')


def test_scopes_stand_for_the_granted_targets_only():
    assert _permits(QDRANT, GET, '/collections/docs/points', targets=('docs', 'notes'))
    assert _permits(QDRANT, POST, '/collections/notes', targets=('docs', 'notes'))
    assert not _permits(QDRANT, GET, '/collections/secret/points', targets=('docs',))
    # a prefix of a target is not the target, nor is a target followed by more
    assert not _permits(QDRANT, GET, '/collections/doc/points', targets=('docs',))
    assert not _permits(QDRANT, GET, '/collections/docsx', targets=('docs',))
    # the cluster's listing names every collection on it, so it is no granted target's
    assert not _permits(QDRANT, GET, '/collections', targets=('docs',))


def test_with_no_target_a_rule_naming_scopes_matches_nothing():
    assert not _permits(QDRANT, GET, '/collections/docs')
    assert not _permits(QDRANT, GET, '/collections')


@pytest.mark.parametrize(
    'target, path, permitted',
    [
        ('a.b', '/collections/a.b/points', True),
        ('a.b', '/collections/aXb/points', False),  # "." is escaped, never "any character"
        ('a|b', '/collections/a|b', True),
        ('a|b', '/collections/a', False),  # "|" is escaped, never an alternation
        ('a)(', '/collections/a)(', True),
        ('my docs', '/collections/my%20docs/points', True),  # as a client escapes it
        ('Docs-2', '/collections/Docs-2', True),
        ('.*', '/collections/anything', False),
    ],
)
def test_targets_are_escaped_into_the_rule(target, path, permitted):
    assert _permits(QDRANT, GET, path, targets=(target,)) is permitted


@pytest.mark.parametrize('target', ['a/b', 'a\\b', '.', '..', '', 'a\nb', 7])
def test_a_target_that_could_span_segments_is_never_matched(target):
    # a target "a/b" would grant collection "a" at /collections/a/b/...
    assert scopes_alternation([target]) is None
    assert not _permits(QDRANT, GET, '/collections/a/b/points', targets=(target,))


@pytest.mark.parametrize(
    'target, path',
    [
        ('a%62', '/collections/a%62/points'),  # a server routes this as "ab"
        ('a%62', '/collections/a%2562/points'),  # the target escaped as a client would
        ('a%62', '/collections/ab/points'),
        ('100%', '/collections/100%25/points'),
    ],
)
def test_a_target_holding_an_escape_is_never_matched(target, path):
    # A server decodes "%" before it routes, so a target holding one could reach another collection
    assert scopes_alternation([target]) is None
    assert not _permits(QDRANT, GET, path, targets=(target,))
    # Beside it, the connection's other targets are matched as ever
    assert _permits(QDRANT, GET, '/collections/docs/points', targets=(target, 'docs'))
    assert not _permits(QDRANT, GET, path, targets=(target, 'docs'))


@pytest.mark.parametrize('name', ['docs', 'My Collection', 'gmail.send', 'a.b', '...', 'Ünïcode'])
def test_a_name_that_is_one_path_segment_is_a_usable_target(name):
    assert usable_target(name)


def test_the_refusal_of_a_target_names_the_field_never_the_value():
    for field in ('scopes', 'fields.scopes', '"collection"'):
        refusal = target_refusal(field)
        assert refusal.startswith(f'{field} holds a name the egress proxy cannot match in a path')
    # Every kind of name usable_target refuses is named in it, so a person knows what to change
    assert all(f'"{part}"' in target_refusal('scopes') for part in ('/', '\\', '%', '.', '..'))


def test_scopes_become_one_group_whatever_the_author_wrote_around_them():
    rules = _rules(allow=[{'url': '^/c/$scopes/x$'}], scoped=True)
    # without the group, "a|b" would split the whole expression in two
    assert _permits(rules, GET, '/c/b/x', targets=('a', 'b'))
    assert not _permits(rules, GET, '/c/b', targets=('a', 'b'))


def test_header_rules_match_every_value_to_allow_and_any_value_to_deny():
    rules = _rules(
        allow=[{'url': '^/', 'header': {'Content-Type': '^application/json(;|$)'}}],
        deny=[{'header': {'x-mode': '^admin$'}}],
    )
    assert _permits(rules, POST, '/x', headers=_headers(content_type='application/json; charset=utf-8'))
    # absent, or sent twice with one value that does not match: not allowed
    assert not _permits(rules, POST, '/x', headers=_headers())
    assert not _permits(rules, POST, '/x', headers=_headers(content_type=['application/json', 'text/html']))
    # a deny value hidden behind another one still denies
    assert not _permits(rules, POST, '/x', headers=_headers(content_type='application/json', x_mode=['user', 'admin']))


def test_every_alternative_is_matched_from_the_paths_start():
    # the engine refuses an alternative outside a group; matched from the start, one could not float anyway
    rules = _rules(deny=[{'url': '^/admin|/keys'}])
    assert not _permits(rules, GET, '/keys/1')
    assert _permits(rules, GET, '/v1/keys/1')


def test_compiled_rules_are_kept_per_set_of_targets():
    rules = _rules(allow=[{'url': '^/c/($scopes)$'}], scoped=True)
    first = rules.matcher(('a',))
    assert rules.matcher(('a',)) is first
    assert rules.matcher(('b',)) is not first


def test_a_pathological_expression_on_a_long_path_stays_fast():
    # catastrophic for a backtracking engine: (a+)+$ against a run of "a" and a "b"
    rules = _rules(allow=[{'url': '^/(a+)+$'}, {'url': '^/(x|x)*y$'}], deny=[{'url': '^/((a|aa)+)+b$'}])
    path = '/' + 'a' * 100_000 + 'c'
    started = time.perf_counter()
    for _ in range(5):
        assert not _permits(rules, GET, path)
    assert _permits(rules, GET, '/' + 'x' * 100_000 + 'y')
    assert time.perf_counter() - started < 2.0


# ==== The shared qdrant type ============================================================

#: Every request store_qdrant makes, with the qdrant-client method that sends it (1.17's REST paths).
NODE_CALLS = [
    (GET, '/collections/docs/exists'),  # collection_exists
    (PUT, '/collections/docs'),  # create_collection
    (GET, '/collections/docs'),  # get_collection
    (PUT, '/collections/docs/index'),  # create_payload_index
    (POST, '/collections/docs/points/scroll'),  # scroll
    (POST, '/collections/docs/points/query'),  # query_points
    (POST, '/collections/docs/points/batch'),  # batch_update_points
    (POST, '/collections/docs/points/delete'),  # delete
    (POST, '/collections/docs/points/payload'),  # set_payload
]

#: The endpoints whose body may name another collection, none of which store_qdrant calls.
LOOKUPS = [
    '/points/search/groups',  # with_lookup
    '/points/query/groups',  # with_lookup, lookup_from
    '/points/recommend/groups',  # with_lookup, lookup_from
    '/points/recommend',  # lookup_from
    '/points/recommend/batch',  # lookup_from
    '/points/discover',  # lookup_from
    '/points/discover/batch',  # lookup_from
    '/points/query/batch',  # lookup_from
]


@pytest.mark.parametrize('method, path', NODE_CALLS)
def test_qdrant_allows_every_request_store_qdrant_makes_on_a_granted_collection(method, path):
    assert _permits(QDRANT, method, path, targets=('docs',))


@pytest.mark.parametrize('method', [GET, DELETE])
@pytest.mark.parametrize('path', ['/collections', '/collections/'])
def test_qdrant_refuses_the_clusters_listing_which_names_every_collection_on_it(method, path):
    assert not _permits(QDRANT, method, path, targets=('docs',))


@pytest.mark.parametrize('method, path', NODE_CALLS)
def test_qdrant_refuses_every_request_on_a_collection_the_connection_does_not_list(method, path):
    assert not _permits(QDRANT, method, path.replace('/docs', '/payroll', 1), targets=('docs',))


@pytest.mark.parametrize('endpoint', LOOKUPS)
def test_qdrant_refuses_an_endpoint_whose_body_may_name_another_collection(endpoint):
    # {"with_lookup": {"collection": "payroll"}} under "docs" would read payroll;
    # the proxy never reads the body, so the path itself is refused
    assert not _permits(QDRANT, POST, f'/collections/docs{endpoint}', targets=('docs',))
    assert not _permits(QDRANT, POST, f'/collections/docs{endpoint}/', targets=('docs',))
    assert not _permits(QDRANT, POST, f'/collections/payroll{endpoint}', targets=('docs',))


@pytest.mark.parametrize(
    'path',
    [
        '/collections/docs/points/recomm%65nd',
        '/collections/docs/points/search/gr%6Fups',
        '/collections/docs/points/query/b%61tch',
        '/collections/docs/p%6Fints/query',
        '/collections/docs/%70oints/scroll',
    ],
)
def test_qdrant_refuses_an_escape_after_the_collection_which_qdrant_decodes_before_routing(path):
    assert not _permits(QDRANT, POST, path, targets=('docs',))


def test_qdrant_allows_an_escape_in_the_collections_own_name():
    assert _permits(QDRANT, POST, '/collections/my%20docs/points/query', targets=('my docs',))
    assert _permits(QDRANT, GET, '/collections/my%20docs', targets=('my docs',))


# ==== Paths no rule is tried on =========================================================


@pytest.mark.parametrize(
    'path, reason',
    [
        ('collections/docs', 'no leading'),
        ('/collections/docs%2Fsecret/points', 'escaped'),
        ('/collections/docs%2fsecret/points', 'escaped'),
        ('/collections/docs%5Csecret', 'escaped'),
        ('/collections/docs%25%32F', 'escaped'),
        ('/collections/docs%00', 'escaped'),
        ('/collections/docs\\..\\secret', 'backslash'),
        ('/collections/docs/../secret', 'dot segment'),
        ('/collections/docs/./points', 'dot segment'),
        ('/collections/docs/%2e%2e/secret', 'dot segment'),
        ('/collections/docs/.%2E/secret', 'dot segment'),
        ('/collections/docs/..', 'dot segment'),
        ('/collections//secret', 'empty segment'),
        ('/collections/docs%zz', 'starts no escape'),
        ('/collections/docs%2', 'starts no escape'),
    ],
)
def test_an_ambiguous_path_is_refused_naming_the_kind_never_the_path(path, reason):
    found = path_ambiguity(path)
    assert found is not None and reason in found
    assert 'secret' not in found and 'docs' not in found


@pytest.mark.parametrize(
    'path', ['/', '/collections/docs/', '/collections/my%20docs/points', '/v1/files/a.b..c', '/x/...', '/a%41b']
)
def test_a_plain_path_passes(path):
    assert path_ambiguity(path) is None
