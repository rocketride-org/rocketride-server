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
import re
import time
from pathlib import Path

import pytest

from ai.egress.credential_types import parse_type
from ai.egress.http_relay import Refused, check_request

from .types_fixture import bearer

import re2

from ai.egress import rules as rules_module
from ai.egress.rules import (
    ANY_MEMBER,
    ANY_TARGETS,
    BodyShapeError,
    Repeat,
    RuleError,
    RuleSet,
    compile_pattern,
    pattern_matches,
    scope_pattern_problem,
    scope_pattern_regex,
    scopes_admit,
    parse_body_path,
    parse_body_target,
    parse_body_targets,
    normalized_path,
    object_path_verdict,
    parse_object_paths,
    parse_rules,
    path_ambiguity,
    pattern_grammar,
    query_pairs,
    trimmed,
    worst_reading,
    reversed_range,
    scopes_alternation,
    target_refusal,
    usable_target,
)

GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS = 'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'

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


def _permits(rules, method, path, targets=(), headers=None, query=''):
    return rules.matcher(targets).permits(method, path, headers or _headers(), query_pairs(query))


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


def test_scopes_stand_only_as_a_whole_group_as_the_engine_reads_them():
    # the engine refused a bare $scopes and the proxy took it (R330): both refuse it now
    for url in ('^/c/$scopes/x$', '^/c/(x$scopes)', '^/c/[$scopes]'):
        with pytest.raises(RuleError, match='must hold \\$scopes as a whole group'):
            parse_rules([{'url': url}], 'allow', allow=True)
    rules = _rules(allow=[{'url': '^/c/($scopes)/x$'}], scoped=True)
    # the alternation stays inside the group: "a|b" does not split the expression in two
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


def test_query_rules_match_every_value_to_allow_and_any_value_to_deny():
    rules = _rules(allow=[{'url': '^/c', 'query': {'restype': '^container$'}}], deny=[{'query': {'comp': '^acl$'}}])
    assert _permits(rules, GET, '/c', query='restype=container&comp=list')
    # absent, a value that does not match, or sent twice with one that does not: not allowed
    assert not _permits(rules, GET, '/c')
    assert not _permits(rules, GET, '/c', query='restype=Container')
    assert not _permits(rules, GET, '/c', query='restype=container&restype=blob')
    # names are read in lower case and values decoded, so neither a spelling nor an escape slips past
    assert _permits(rules, GET, '/c', query='RESTYPE=contain%65r')
    # a deny value hidden behind another one still denies
    assert not _permits(rules, GET, '/c', query='restype=container&comp=list&comp=acl')


def test_query_names_must_all_match_to_allow_and_one_is_enough_to_deny():
    rules = _rules(
        allow=[{'url': '^/b/?$', 'queryNames': '^(list-type|prefix)$'}, {'url': '^/b/.'}],
        deny=[{'url': '^/b/.', 'queryNames': '^acl$'}],
        scoped=False,
    )
    # a bucket with no query, or only the parameters the rule names
    assert _permits(rules, GET, '/b') and _permits(rules, GET, '/b/', query='list-type=2&prefix=a')
    # any parameter it does not name, in any case, a name with no value included
    assert not _permits(rules, GET, '/b', query='list-type=2&policy')
    assert not _permits(rules, GET, '/b', query='Policy')
    # an object, which an allow rule takes: the deny alone refuses ?acl, among other parameters or by itself
    assert _permits(rules, GET, '/b/key', query='versionId=1')
    assert not _permits(rules, GET, '/b/key', query='versionId=1&acl')
    assert not _permits(rules, GET, '/b/key', query='ACL')


@pytest.mark.parametrize(
    'rule, match',
    [
        ({'url': '^/', 'query': []}, 'query is an object'),
        ({'url': '^/', 'query': {}}, 'query is an object'),
        ({'url': '^/', 'query': {'a b': '^x'}}, 'not a parameter name'),
        ({'url': '^/', 'query': {'a': 'x'}}, 'anchored'),
        ({'url': '^/', 'query': {'a': '^($scopes)'}}, 'stands only in a url'),
        ({'url': '^/', 'queryNames': 'acl'}, 'anchored'),
        ({'url': '^/', 'queryNames': '^($scopes)$'}, 'stands only in a url'),
        ({'url': '^/', 'queryNames': ['^a$']}, 'regular expression'),
        ({'url': '^/', 'queries': {'a': '^x'}}, 'url, method, header, query and queryNames'),
    ],
)
def test_a_query_condition_that_is_not_well_formed_is_refused(rule, match):
    with pytest.raises(RuleError, match=match):
        parse_rules([rule], 'allow', allow=True)


# ==== A reversed range, refused by both parsers =======================================

#: Patterns with a reversed range in a class, and the range as the refusal names it. libc++'s
#: std::regex accepts each (it matches nothing), so the engine's reversedRange finds them itself
#: (services.cpp, its test "a reversed range is refused by the engine, not the library"), and this
#: side refuses the same ones in the same words before RE2 is asked.
REVERSED_RANGES = [
    (r'^/c/[z-a]', 'z-a'),
    (r'^/c/[^z-a]', 'z-a'),
    (r'^/c/[0-9b-a]', 'b-a'),
    (r'^/c/[a-z-0z-a]', 'z-a'),
    (r'^/c/[\x5a-\x41]', r'\x5a-\x41'),
    (r'^/c/[a-\]]', r'a-\]'),
    (r'^/c/[\]-\-]', r'\]-\-'),
    (r'^/c/[\n-\t]', r'\n-\t'),
    ('^/c/[é-z]', 'é-z'),
    (r'^/c/[a]/[z-a]', 'z-a'),
    # A named element's "]" does not end the class
    (r'^/c/[[:alpha:]z-a]', 'z-a'),
    # ... and a member with no value starts no range
    (r'^/c/[[:alpha:]-z-a]', 'z-a'),
]

#: Patterns with no reversed range that the grammar refuses for another reason (R330): a "-" after a
#: range, and a POSIX class.
CLASSES_OUTSIDE_THE_GRAMMAR = [
    (r'^/c/[a-z-0]', 'has a - in a class that is neither a range nor its first or last member'),
    (r'^/c/[[:alpha:]a-z]', 'has a [ inside a class'),
    (r'^/c/[[:digit:]]', 'has a [ inside a class'),
]

#: Patterns that still load: an escaped "-" is no range, an escaped "]" starts one, "-" first or
#: last is itself, a negated class, an escaped "[" opens no class.
CLASSES_THAT_LOAD = [
    r'^/c/[a\-z]',
    r'^/c/[\]-a]',
    r'^/c/[\]a]',
    r'^/c/[-a]',
    r'^/c/[a-]',
    r'^/c/[^/]+$',
    r'^/c/[\--/]',
    r'^/c/[+--]',
    r'^/c/[\x41-\x5a]',
    r'^/c/[a-a]',
    r'^/c/\[z-a\]',
]


@pytest.mark.parametrize('pattern, span', REVERSED_RANGES)
def test_a_reversed_range_is_refused_in_the_engines_words_before_re2_is_asked(pattern, span):
    message = f'"{pattern}" has a reversed range {span} in a class'
    assert reversed_range(pattern) == message
    with pytest.raises(RuleError) as refused:
        parse_rules([{'url': pattern}], 'allow', allow=True)
    assert str(refused.value) == f"allow rule 1's url {message}"


def test_a_reversed_range_is_refused_in_a_header_a_query_parameter_and_query_names():
    for rule, where in [
        ({'header': {'x-mode': '^[9-0]'}}, 'deny rule 1\'s header "x-mode" "^[9-0]"'),
        ({'query': {'comp': '^[9-0]'}}, 'deny rule 1\'s query "comp" "^[9-0]"'),
        ({'queryNames': '^[9-0]'}, 'deny rule 1\'s queryNames "^[9-0]"'),
    ]:
        with pytest.raises(RuleError) as refused:
            parse_rules([rule], 'deny', allow=False)
        assert str(refused.value) == f'{where} has a reversed range 9-0 in a class'


@pytest.mark.parametrize('pattern', CLASSES_THAT_LOAD)
def test_a_class_with_no_reversed_range_loads(pattern):
    assert reversed_range(pattern) is None
    parse_rules([{'url': pattern}], 'allow', allow=True)


@pytest.mark.parametrize('pattern, refusal', CLASSES_OUTSIDE_THE_GRAMMAR)
def test_a_class_with_no_reversed_range_outside_the_grammar_is_refused_by_it(pattern, refusal):
    assert reversed_range(pattern) is None
    assert pattern_grammar(pattern).startswith(f'"{pattern}" {refusal}')
    with pytest.raises(RuleError, match=re.escape(refusal)):
        parse_rules([{'url': pattern}], 'allow', allow=True)


def test_a_range_ending_in_a_class_escape_is_refused_by_the_grammar():
    # no reversed range to find; the grammar refuses it in the engine's words, before RE2 is asked
    assert reversed_range(r'^/c/[a-\d]') is None
    with pytest.raises(RuleError, match='has a range with a class escape such as'):
        parse_rules([{'url': r'^/c/[a-\d]'}], 'allow', allow=True)


#: Patterns inside the grammar both regex engines read alike (R330): one of each construct it takes.
#: The engine's test "a pattern outside the grammar is refused" loads the same list.
GRAMMAR_TAKES = [
    r'^/',
    r'^/a.b$',
    r'^/v1\.0/\(x\)\[y\]\{z\}\*\+\?\|\^\$\/\-\!\#',
    r'^/\d+\D\w*\W?\bx\B',
    r'^/\n\r\t\f\v\x41\x7f',
    r'^/(a|b)(?:c|)()',
    r'^/(?:a(b(c)))',
    r'^/a*?b+?c??d{2}e{2,}f{2,5}g{0,1000}?',
    r'^/[^/]+[$][a-z0-9_.-][-a][a-][\]\[\-\\][\d\w\D\W][\n-\r][\x00-\x7f][.$|()*+?{}^]',
    r'^/c/($scopes)(/|$)',
    r'^/c/(?:$scopes)/?$',
    r'^(/a)?$',
    r'^ x',
]

#: Patterns outside it, and the refusal each gets in both parsers (after ``"<pattern>" ``).
GRAMMAR_REFUSES = [
    ('^/\x01', 'holds a control or non-ASCII character'),
    ('^/\t', 'holds a control or non-ASCII character'),
    ('^/é', 'holds a control or non-ASCII character'),
    ('^/[é]', 'holds a control or non-ASCII character'),
    ('^/\\é', 'holds a control or non-ASCII character'),
    ('^/\\', 'ends with a lone \\'),
    (r'^/(a)\1', 'uses a backreference'),
    (r'^/(?<n>a)\k<n>', 'uses a (? form other than (?:, which a linear-time engine refuses'),
    (r'^/\s', 'uses the escape \\s, which not every regex engine reads alike'),
    (r'^/\S', 'uses the escape \\S, which not every regex engine reads alike'),
    (r'^/\p{L}', 'uses the escape \\p, which not every regex engine reads alike'),
    (r'^/\Qa\E', 'uses the escape \\Q, which not every regex engine reads alike'),
    (r'^/a\z', 'uses the escape \\z, which not every regex engine reads alike'),
    (r'^/\Aa', 'uses the escape \\A, which not every regex engine reads alike'),
    (r'^/\a', 'uses the escape \\a, which not every regex engine reads alike'),
    (r'^/\u0041', 'uses the escape \\u, which not every regex engine reads alike'),
    (r'^/\cJ', 'uses the escape \\c, which not every regex engine reads alike'),
    (r'^/\012', 'uses the escape \\0, which not every regex engine reads alike'),
    (r'^/\_', 'uses the escape \\_, which not every regex engine reads alike'),
    (r'^/[\b]', 'uses the escape \\b, which not every regex engine reads alike'),
    (r'^/[\1]', 'uses the escape \\1, which not every regex engine reads alike'),
    (r'^/\x{41}', 'has a \\x escape that is not two hex digits of an ASCII character'),
    (r'^/\x80', 'has a \\x escape that is not two hex digits of an ASCII character'),
    (r'^/\x4', 'has a \\x escape that is not two hex digits of an ASCII character'),
    (r'^/\$scopes', 'escapes a $ before a name: write [$] for the character'),
    (r'^/c/$scopes', 'must hold $scopes as a whole group: ($scopes)'),
    (r'^/c/[$scopes]', 'must hold $scopes as a whole group: ($scopes)'),
    (r'^/c/($scopes|x)', 'must hold $scopes as a whole group: ($scopes)'),
    (r'^/c/($apikey)', 'names $apikey: a rule may name only $scopes'),
    (r'^/(?i)a', 'uses a (? form other than (?:, which a linear-time engine refuses'),
    (r'^/(?s:.)', 'uses a (? form other than (?:, which a linear-time engine refuses'),
    (r'^/(?P<n>a)', 'uses a (? form other than (?:, which a linear-time engine refuses'),
    (r'^/(?', 'uses a (? form other than (?:, which a linear-time engine refuses'),
    ('^/' + '(' * 65 + ')' * 65, 'nests groups deeper than 64 levels'),
    (r'^/a)', 'closes a group it never opened'),
    (r'^/a|b', 'has an alternative outside a group, which is not anchored'),
    (r'^/(a', 'leaves a group or a class open'),
    (r'^/[a', 'leaves a group or a class open'),
    (r'^/[^', 'leaves a group or a class open'),
    (r'^*', 'has a repeat with nothing before it to repeat'),
    (r'^/a$*', 'has a repeat with nothing before it to repeat'),
    (r'^/\b+', 'has a repeat with nothing before it to repeat'),
    (r'^/(*a)', 'has a repeat with nothing before it to repeat'),
    (r'^/(a|*)', 'has a repeat with nothing before it to repeat'),
    (r'^/a**', 'has a repeat with nothing before it to repeat'),
    (r'^/a*+', 'has a repeat with nothing before it to repeat'),
    (r'^/a{2}{3}', 'has a repeat with nothing before it to repeat'),
    (r'^/a???', 'has a repeat with nothing before it to repeat'),
    (r'^{2}', 'has a repeat with nothing before it to repeat'),
    (r'^/a{', 'has a lone {: write \\{ for the character'),
    (r'^/a{,3}', 'has a lone {: write \\{ for the character'),
    (r'^/a{x}', 'has a lone {: write \\{ for the character'),
    (r'^/a{2,3', 'has a lone {: write \\{ for the character'),
    (r'^/a}', 'has a lone }: write \\} for the character'),
    (r'^/a]', 'has a lone ]: write \\] for the character'),
    (r'^/a{1001}', 'has a repeat count above 1000, or with its least above its most'),
    (r'^/a{2,1001}', 'has a repeat count above 1000, or with its least above its most'),
    (r'^/a{99999999999999999999}', 'has a repeat count above 1000, or with its least above its most'),
    (r'^/a{3,2}', 'has a repeat count above 1000, or with its least above its most'),
    (r'^/[]a]', 'has a class that is empty or starts with ] (write \\] for the character)'),
    (r'^/[^]a]', 'has a class that is empty or starts with ] (write \\] for the character)'),
    (r'^/[]', 'has a class that is empty or starts with ] (write \\] for the character)'),
    (
        r'^/[[:alpha:]]',
        'has a [ inside a class (write \\[ for the character; a POSIX class such as [:alpha:] is not read alike)',
    ),
    (
        r'^/[a[]',
        'has a [ inside a class (write \\[ for the character; a POSIX class such as [:alpha:] is not read alike)',
    ),
    (
        r'^/[a-c-e]',
        'has a - in a class that is neither a range nor its first or last member (write \\- for the character)',
    ),
    (r'^/[\d-z]', 'has a range with a class escape such as \\d at one end'),
    (r'^/[a-\w]', 'has a range with a class escape such as \\d at one end'),
]


@pytest.mark.parametrize('pattern', GRAMMAR_TAKES)
def test_a_pattern_inside_the_grammar_loads(pattern):
    assert pattern_grammar(pattern) is None
    parse_rules([{'url': pattern}], 'allow', allow=True)


@pytest.mark.parametrize('pattern, refusal', GRAMMAR_REFUSES)
def test_a_pattern_outside_the_grammar_is_refused_in_the_engines_words(pattern, refusal):
    message = f'"{pattern}" {refusal}'
    assert pattern_grammar(pattern) == message
    with pytest.raises(RuleError) as refused:
        parse_rules([{'url': pattern}], 'allow', allow=True)
    assert str(refused.value) == f"allow rule 1's url {message}"


def test_the_grammar_reads_every_expression_of_a_rule():
    for rule, where in [
        ({'header': {'x-mode': r'^\s'}}, 'deny rule 1\'s header "x-mode" "^\\s"'),
        ({'query': {'comp': r'^\s'}}, 'deny rule 1\'s query "comp" "^\\s"'),
        ({'queryNames': r'^\s'}, 'deny rule 1\'s queryNames "^\\s"'),
    ]:
        with pytest.raises(RuleError) as refused:
            parse_rules([rule], 'deny', allow=False)
        assert str(refused.value) == f'{where} uses the escape \\s, which not every regex engine reads alike'


def test_a_pattern_longer_than_the_engine_takes_is_refused():
    pattern = '^/' + 'a' * 1023
    with pytest.raises(RuleError, match='is of 1025 characters: a pattern is at most 1024'):
        parse_rules([{'url': pattern}], 'allow', allow=True)
    parse_rules([{'url': pattern[:-1]}], 'allow', allow=True)


def test_every_shared_rule_pattern_passes_both_parsers_checks():
    # the engine's half is its test "every shared type's rules pass the checks"
    lines = SHARED_TYPES.read_text(encoding='utf-8').splitlines()
    shared = json.loads('\n'.join(line for line in lines if not line.lstrip().startswith('//')))
    checked = set()
    for name, schema in shared['credentials'].items():
        rules = schema.get('allow', []) + schema.get('deny', [])
        targets = schema.get('bodyTargets', [])
        for rule in rules + targets:
            patterns = [rule[key] for key in ('url', 'queryNames') if key in rule]
            patterns += [pattern for key in ('header', 'query') for pattern in rule.get(key, {}).values()]
            for pattern in patterns:
                assert reversed_range(pattern) is None, (name, pattern)
                compile_pattern(pattern.replace('$scopes', '(?:x)'))
            checked.add(name)
        if rules:
            parse_rules(rules, name, allow=False)
        if targets:
            parse_body_targets(targets, name)
    assert len(checked) >= 14  # the types with rules the file holds today


S3 = _shared_rules('s3')
AZURE_BLOB = _shared_rules('azure_blob')


@pytest.mark.parametrize(
    'method, path, query, permitted',
    [
        # objects in a listed bucket, by any method, with the queries an object takes
        (GET, '/photos/a.jpg', '', True),
        (PUT, '/photos/a.jpg', 'partNumber=1&uploadId=x', True),
        (POST, '/photos/a.jpg', 'uploads', True),
        (DELETE, '/photos/a.jpg', 'versionId=3', True),
        # the bucket: listed, located, checked, its objects deleted in a batch
        (GET, '/photos', 'list-type=2&prefix=a%2F&continuation-token=x', True),
        (GET, '/photos/', 'location', True),
        (HEAD, '/photos', '', True),
        (POST, '/photos', 'delete', True),
        # anything else on the bucket: its policy, ACL, lifecycle, a cased name, a subresource beside a listing
        (GET, '/photos', 'policy', False),
        (GET, '/photos', 'acl', False),
        (PUT, '/photos', 'lifecycle', False),
        (GET, '/photos', 'Policy', False),
        (GET, '/photos', 'list-type=2&policy', False),
        (POST, '/photos', 'delete&policy', False),
        (POST, '/photos', '', False),
        # created or deleted
        (PUT, '/photos', '', False),
        (DELETE, '/photos', '', False),
        # an object's ACL, retention, legal hold: read, they change nothing; written, refused
        (GET, '/photos/a.jpg', 'acl', True),
        (PUT, '/photos/a.jpg', 'acl', False),
        (PUT, '/photos/a.jpg', 'retention', False),
        # another bucket, and the account's bucket listing
        (GET, '/payroll/a.jpg', '', False),
        (GET, '/', '', False),
    ],
)
def test_s3_reaches_its_buckets_objects_and_listings_and_nothing_else_on_a_bucket(method, path, query, permitted):
    assert _permits(S3, method, path, targets=('photos',), query=query) is permitted


@pytest.mark.parametrize(
    'method, path, query, permitted',
    [
        # blobs in a listed container, by any method
        (GET, '/photos/a.jpg', '', True),
        (PUT, '/photos/a.jpg', 'comp=block&blockid=AAAA', True),
        (DELETE, '/photos/a.jpg', '', True),
        # the container itself, read, only as a container (restype=container)
        (GET, '/photos', 'restype=container&comp=list&prefix=a', True),
        (HEAD, '/photos', 'restype=container', True),
        (GET, '/photos/', 'restype=container&comp=metadata', True),
        # /photos with no restype is the blob "photos" in the account's $root container
        (GET, '/photos', '', False),
        (GET, '/photos', 'comp=list', False),
        (GET, '/photos', 'restype=Container', False),
        # a container created, deleted or its access set
        (PUT, '/photos', 'restype=container', False),
        (DELETE, '/photos', 'restype=container', False),
        (PUT, '/photos', 'restype=container&comp=acl', False),
        # another container, and the account
        (GET, '/payroll/a.jpg', '', False),
        (GET, '/', 'comp=list', False),
    ],
)
def test_azure_blob_reaches_its_containers_blobs_and_the_container_only_as_one(method, path, query, permitted):
    assert _permits(AZURE_BLOB, method, path, targets=('photos',), query=query) is permitted


@pytest.mark.parametrize(
    'method, path, query, headers',
    [
        # a copy from another bucket, whole or by range, into a granted one
        (PUT, '/photos/loot', '', {'x_amz_copy_source': '/payroll/salaries.csv'}),
        (PUT, '/photos/loot', 'partNumber=1&uploadId=x', {'x_amz_copy_source': '/payroll/salaries.csv'}),
        (PUT, '/photos/loot', 'partNumber=1&uploadId=x', {'x_amz_copy_source_range': 'bytes=0-9'}),
        # even from the granted bucket itself: objstore copies nothing
        (PUT, '/photos/b', '', {'x_amz_copy_source': '/photos/a'}),
        # an object written open to anyone, or with grants
        (PUT, '/photos/a.jpg', '', {'x_amz_acl': 'public-read'}),
        (PUT, '/photos/a.jpg', '', {'x_amz_grant_read': 'uri="http://acs.amazonaws.com/groups/global/AllUsers"'}),
        (POST, '/photos/a.jpg', 'uploads', {'x_amz_grant_full_control': 'id=someone'}),
        (PUT, '/photos/a.jpg', '', {'x_amz_grant_write_acp': 'id=someone'}),
        # object-lock settings on a write
        (PUT, '/photos/a.jpg', '', {'x_amz_object_lock_mode': 'COMPLIANCE'}),
        (PUT, '/photos/a.jpg', '', {'x_amz_object_lock_retain_until_date': '2099-01-01T00:00:00Z'}),
        (PUT, '/photos/a.jpg', '', {'x_amz_object_lock_legal_hold': 'ON'}),
        (DELETE, '/photos/a.jpg', '', {'x_amz_bypass_governance_retention': 'true'}),
        # a restore, whose Select output may name another bucket
        (POST, '/photos/a.jpg', 'restore', {}),
        # a refused header written in the query, in any case
        (PUT, '/photos/a', 'x-amz-copy-source=/payroll/a', {}),
        (PUT, '/photos/a', 'X-Amz-Acl=public-read', {}),
        (GET, '/photos', 'list-type=2&x-amz-security-token=x', {}),
    ],
)
def test_s3_refuses_a_copy_an_open_object_a_lock_and_a_restore(method, path, query, headers):
    assert not _permits(S3, method, path, targets=('photos',), headers=_headers(**headers), query=query)


@pytest.mark.parametrize(
    'method, path, query, headers',
    [
        (PUT, '/photos/a.jpg', 'comp=immutabilityPolicies', {}),
        (PUT, '/photos/a.jpg', 'comp=IMMUTABILITYPOLICIES', {}),
        (DELETE, '/photos/a.jpg', 'comp=immutabilityPolicies', {}),
        (PUT, '/photos/a.jpg', 'comp=legalhold', {}),
        (PUT, '/photos/a.jpg', 'comp=LegalHold', {}),
        (PUT, '/photos/a.jpg', '', {'x_ms_immutability_policy_until_date': 'Fri, 01 Jan 2099 00:00:00 GMT'}),
        (PUT, '/photos/a.jpg', '', {'x_ms_immutability_policy_mode': 'locked'}),
        (PUT, '/photos/a.jpg', '', {'x_ms_legal_hold': 'true'}),
    ],
)
def test_azure_blob_refuses_an_immutability_policy_and_a_legal_hold(method, path, query, headers):
    assert not _permits(AZURE_BLOB, method, path, targets=('photos',), headers=_headers(**headers), query=query)


@pytest.mark.parametrize(
    'query',
    [
        'comp=legalhold%20',
        'comp=%20legalhold',
        'comp=legalhold%C2%A0',
        'comp=legalhold%C2%85',
        'comp=legalhold%E2%80%8B',
        'comp=%EF%BB%BFlegalhold',
        'comp=legalhold%E3%80%80%20',
        'comp%20=legalhold',
        'comp%C2%A0=immutabilityPolicies',
    ],
)
def test_azure_blobs_deny_reads_a_query_value_or_name_as_a_server_that_trims_it_does(query):
    # R338: none is a control character, so R316 lets each through to the rules; a server that
    # trims reads each as comp=legalhold or comp=immutabilityPolicies, which deny[3] refuses
    assert not _permits(AZURE_BLOB, PUT, '/photos/a.jpg', targets=('photos',), query=query)


def test_a_trimmed_spelling_is_denied_and_never_allowed():
    rules = _rules(
        allow=[{'url': '^/', 'query': {'restype': '^container$'}}],
        deny=[{'queryNames': '^(acl)$'}, {'query': {'comp': '^legalhold$'}}],
    )
    # a deny reads the name and the value trimmed
    assert not _permits(rules, GET, '/c', query='restype=container&acl%20')
    assert not _permits(rules, GET, '/c', query='restype=container&comp=legalhold%C2%A0')
    # an allow reads them as sent: a spelling that trims to an allowed value is not allowed
    assert _permits(rules, GET, '/c', query='restype=container')
    assert not _permits(rules, GET, '/c', query='restype=container%20')
    # a value that only holds a space inside is no trimmed spelling
    assert _permits(rules, GET, '/c', query='restype=container&comp=legal%20hold')


def test_trimmed_takes_whitespace_zero_width_spaces_and_byte_order_marks_from_both_ends():
    assert trimmed(' a b\u00a0') == 'a b'
    assert trimmed('\u200b\ufeff\u0085a\u3000\u200b') == 'a'
    assert trimmed('a\u200bb') == 'a\u200bb'
    assert trimmed('') == ''


# ==== R337: a deny rule reads the path a server normalizes ============================


def test_normalized_path_decodes_escaped_unreserved_characters_only():
    assert normalized_path('/c/d%65lete%2Fx%20y%7e%2D%2e') == '/c/delete%2Fx%20y~-.'
    assert normalized_path('/c/plain') == '/c/plain'


@pytest.mark.parametrize('path', ['/c/x/d%65lete', '/c/x/%64%65%6C%65%74%65', '/c/%78/delete'])
def test_a_deny_on_a_segment_cannot_be_dodged_by_an_escaped_letter(path):
    # check_request hands the deny rules each reading of the path
    ctype = parse_type('acme', bearer(allow=[{'url': '^/'}], deny=[{'url': '^/c/[^/]+/delete$'}]))
    with pytest.raises(Refused):
        check_request(ctype, (), GET, path, _headers())
    check_request(ctype, (), GET, '/c/x/deleted', _headers())


def test_a_deny_on_an_object_path_cannot_be_dodged_by_an_escape_a_dot_or_a_backslash():
    # R261: on an object path a deny rule also reads the most lenient reading of all
    ctype = parse_type(
        'acme',
        bearer(
            'https://store.example.com',
            names=('apikey',),
            scoped=True,
            allow=[{'url': '^/($scopes)/.'}],
            deny=[{'url': '^/($scopes)/secret/'}],
            objectPaths=['/{scope}/{object*}'],
        ),
    )
    for path in (
        '/b/secret%2Fx',
        '/b/s%65cret/x',
        '/b/x/../secret/y',
        '/b/secret%5Cx',
        '/b/secret%252Fx',
        '/b/secret\\x',
        # kept, the empty segment is what ".." takes (/b/x/secret/y); merged, it reaches /b/secret/y
        '/b/x//../secret/y',
    ):
        with pytest.raises(Refused):
            check_request(ctype, ('b',), GET, path, _headers())
    for path in ('/b/secrets/x', '/b/x/secret', '/b/secret'):
        check_request(ctype, ('b',), GET, path, _headers())


def test_an_allow_reads_the_path_as_sent_so_an_escape_never_widens_it():
    # through check_request, which hands the matcher the normalized reading (/c/a) beside the raw path
    ctype = parse_type('acme', bearer(allow=[{'url': '^/c/a$'}]))
    check_request(ctype, (), GET, '/c/a', _headers())
    with pytest.raises(Refused):
        check_request(ctype, (), GET, '/c/%61', _headers())


# ==== R261: object paths ================================================================


def test_the_worst_reading_decodes_until_nothing_changes_reads_a_backslash_as_a_slash_and_resolves_dots():
    assert worst_reading('/b/a%2F..%2Fc') == '/b/c'
    assert worst_reading('/b/%252E%252E/x') == '/x'
    assert worst_reading('/b/a%5C..%5C..%5Cx') == '/x'
    assert worst_reading('/b/a\\..\\c') == '/b/c'
    assert worst_reading('/b/a//c/.') == '/b/a//c/'
    assert worst_reading('/b/..') == '/'
    # slashes merged before the dots, as nginx's merge_slashes does
    assert worst_reading('/b/a//../../x') == '/b/x'
    assert worst_reading('/b/a//../../x', merged=True) == '/x'


#: Forms of ``objectPaths`` both parsers take. The engine's test "an objectPaths
#: member is checked in the proxy's words" reads the same lists.
OBJECT_PATHS_TAKEN = [
    ['/{scope}/{object*}'],
    ['/storage/v1/b/{scope}/o/{object}', '/download/storage/v1/b/{scope}/o/{object}'],
    ['/a.b~c_d-e/{scope}/{object}'],
    ['/{scope}/{object}'] * 8,
]

#: Forms both refuse, and the refusal each gets (after ``objectPaths: ``).
OBJECT_PATHS_REFUSED = [
    ([], 'it lists 1 to 8 path templates'),
    ('/{scope}/{object*}', 'it lists 1 to 8 path templates'),
    (['/{scope}/{object}'] * 9, 'it lists 1 to 8 path templates'),
    ([7], 'each template starts with "/"'),
    (['{scope}/{object}'], 'each template starts with "/"'),
    (['/b/{object}'], '"/b/{object}" holds {scope} exactly once'),
    (['/{scope}/{scope}/{object}'], '"/{scope}/{scope}/{object}" holds {scope} exactly once'),
    (['/{scope}/o'], '"/{scope}/o" ends with {object} or {object*}'),
    (['/{scope}'], '"/{scope}" ends with {object} or {object*}'),
    (
        ['/{object}/{scope}/{object}'],
        '"/{object}/{scope}/{object}" has the segment "{object}", which is neither {scope}, {object} nor a '
        'literal of letters, digits, "-", ".", "_" or "~"',
    ),
    (
        ['/a/../{scope}/{object}'],
        '"/a/../{scope}/{object}" has the segment "..", which is neither {scope}, {object} nor a '
        'literal of letters, digits, "-", ".", "_" or "~"',
    ),
    (
        ['/a b/{scope}/{object}'],
        '"/a b/{scope}/{object}" has the segment "a b", which is neither {scope}, {object} nor a '
        'literal of letters, digits, "-", ".", "_" or "~"',
    ),
    (
        ['//{scope}/{object}'],
        '"//{scope}/{object}" has the segment "", which is neither {scope}, {object} nor a '
        'literal of letters, digits, "-", ".", "_" or "~"',
    ),
]


@pytest.mark.parametrize('raw', OBJECT_PATHS_TAKEN)
def test_an_object_paths_form_both_parsers_take_is_read(raw):
    assert len(parse_object_paths(raw, 'objectPaths')) == len(raw)


@pytest.mark.parametrize('raw, refusal', OBJECT_PATHS_REFUSED)
def test_an_object_paths_form_both_parsers_refuse_is_refused_in_the_engines_words(raw, refusal):
    with pytest.raises(RuleError) as refused:
        parse_object_paths(raw, 'objectPaths')
    assert str(refused.value) == f'objectPaths: {refusal}'


#: S3's and Azure's object path, and Cloud Storage's two.
REST = parse_object_paths(['/{scope}/{object*}'], 'objectPaths')
GCS = parse_object_paths(['/storage/v1/b/{scope}/o/{object}', '/download/storage/v1/b/{scope}/o/{object}'], 'gcs')

#: Names each store takes, as their SDKs escape them: each goes on untouched.
REST_NAMES = [
    'a%2Fb.txt',
    'a%25b',
    'a%5Cb',
    'a\\b',
    'a/./b',
    'a/../b',
    './x',
    'a//b',
    '/leading',
    'a%20b+c',
    'caf%C3%A9',
    'a%7Eb',
    'a%2F..%2Fb',
    'a%5C..%5Cb',
    'a/%2E%2E/b',
    'trailing/.',
    'a%0Ab',
]
GCS_NAMES = ['a%2Fb.txt', 'a%25b', 'a%5Cb', 'a%20b%2Bc', 'caf%C3%A9', 'a~b', 'a%2F..%2Fb', '.a']


@pytest.mark.parametrize('name', REST_NAMES)
def test_an_object_name_s3_and_azure_take_goes_on_untouched(name):
    verdict = object_path_verdict(f'/b/{name}', REST)
    assert verdict.fits and verdict.refusal is None
    assert all(reading.startswith('/b/') for reading in verdict.readings)


@pytest.mark.parametrize('root', ['/storage/v1/b/b/o/', '/download/storage/v1/b/b/o/'])
@pytest.mark.parametrize('name', GCS_NAMES)
def test_an_object_name_cloud_storage_takes_goes_on_untouched(root, name):
    verdict = object_path_verdict(root + name, GCS)
    assert verdict.fits and verdict.refusal is None


CLIMB = "The object name climbs above its bucket with '..'; such a name cannot be sent safely"
BACK = (
    "The object name reads back to its bucket: once '.', '..' and '//' are read it names no object; "
    'such a name cannot be sent safely'
)
BUCKET = 'The bucket segment is empty, a dot segment, or holds a "/", "\\", "%" or control character once decoded'
NUL = 'The object name holds an escaped NUL (%00), which no store takes in a name'
BAD = 'The object name holds a "%" that starts no escape (a "%" is written %25)'


@pytest.mark.parametrize(
    'paths, path, refusal',
    [
        (REST, '/b/../x/k', CLIMB),
        (REST, '/b/a/../../x/k', CLIMB),
        (REST, '/b/%2E%2E/x/k', CLIMB),
        (REST, '/b/..%2Fx', CLIMB),
        (REST, '/b/..%5Cx', CLIMB),
        (REST, '/b/..\\x', CLIMB),
        (REST, '/b/%252E%252E/x', CLIMB),
        (REST, '/b/..', CLIMB),
        (REST, '/b/a/../..', CLIMB),
        # a router that merges slashes before it resolves dots (nginx's merge_slashes) reads these into
        # another bucket; kept, an empty segment would be a level ".." takes
        (REST, '/b/a//../../x/k', CLIMB),
        (REST, '/b//../x/k', CLIMB),
        (REST, '/b/a/%2F/../../x', CLIMB),
        (REST, '/b/a%2F%2F..%2F..%2Fx', CLIMB),
        (REST, '/b/a%252F%252F..%252F..%252Fx', CLIMB),
        (REST, '/b/a\\\\..\\..\\x', CLIMB),
        # names that read back to the bucket itself (the kept or the merged reading), escaped or not
        (REST, '/b/a/..', BACK),
        (REST, '/b/./', BACK),
        (REST, '/b/.', BACK),
        (REST, '/b//', BACK),
        (REST, '/b/a//..', BACK),
        (REST, '/b/a/../', BACK),
        (REST, '/b/a/%2E%2E', BACK),
        (REST, '/b/a%2F..', BACK),
        (REST, '/b/%2E', BACK),
        (GCS, '/storage/v1/b/b/o/%2E', BACK),
        (REST, '/b%2Fx/k', BUCKET),
        (REST, '/b%5C/k', BUCKET),
        (REST, '/b%25/k', BUCKET),
        (REST, '/./k', BUCKET),
        (REST, '/../k', BUCKET),
        (REST, '/%2E%2E/k', BUCKET),
        (REST, '//k', BUCKET),
        (REST, '/b%0A/k', BUCKET),
        (REST, '/b%zz/k', BUCKET),
        (REST, '/b/a%00b', NUL),
        (REST, '/b/a%2500b', NUL),
        # a NUL a later ".." removes from both readings is refused on the name as decoded
        (REST, '/b/%00/../x', NUL),
        (REST, '/b/a%2500/../x', NUL),
        (REST, '/b/a%zzb', BAD),
        (REST, '/b/a%', BAD),
        (GCS, '/storage/v1/b/b/o/..%2F..%2Fx%2Fo%2Fk', CLIMB),
        (GCS, '/storage/v1/b/b/o/%2E%2E', CLIMB),
        (GCS, '/storage/v1/b/b/o/a%2F%2F..%2F..%2Fx', CLIMB),
        (GCS, '/storage/v1/b/b/o/a%252F%252F..%252F..%252Fx', CLIMB),
        (GCS, '/download/storage/v1/b/b/o/..%2Facl', CLIMB),
        (GCS, '/storage/v1/b/b%2Fo/o/k', BUCKET),
        (GCS, '/storage/v1/b/b/o/a%00', NUL),
    ],
)
def test_a_path_that_cannot_be_sent_safely_is_refused_naming_why(paths, path, refusal):
    verdict = object_path_verdict(path, paths)
    assert verdict.fits and verdict.refusal == refusal


@pytest.mark.parametrize(
    'paths, path',
    [
        # no name after the scope: a bucket's own request, judged whole by path_ambiguity
        (REST, '/b'),
        (REST, '/b/'),
        (REST, '/'),
        (GCS, '/storage/v1/b/b/o'),
        (GCS, '/storage/v1/b/b'),
        # a raw "/" in a one-segment name: no object path of Cloud Storage's
        (GCS, '/storage/v1/b/b/o/a/b'),
        # another literal: not the template
        (GCS, '/storage/v1/b/b/x/k'),
        (GCS, '/upload/storage/v1/b/b/o'),
    ],
)
def test_a_path_that_is_no_object_path_is_left_to_path_ambiguity(paths, path):
    assert not object_path_verdict(path, paths).fits


# ==== R261 through the shipped types ===================================================


def _shipped(name):
    """A shipped type as the engine resolves it (the snapshot)."""
    from .types_fixture import fixture_types

    return fixture_types().get(name)


@pytest.mark.parametrize(
    'path, query',
    [
        ('/storage/v1/b/photos/o', 'projection=noAcl&prefix=a%2F&maxResults=100'),
        ('/storage/v1/b/photos/o', 'pageToken=abc'),
        ('/storage/v1/b/photos/o/a%2Fb.txt', 'projection=noAcl'),
        ('/storage/v1/b/photos/o/a%25b%5Cc', ''),
        ('/storage/v1/b/photos/o/caf%C3%A9%20%2B', 'generation=12'),
        ('/download/storage/v1/b/photos/o/a%2Fb.txt', 'alt=media'),
        ('/download/storage/v1/b/photos/o/a%2Fb.txt', 'alt=media&generation=12'),
    ],
)
def test_google_storage_lists_reads_metadata_and_downloads_any_object_name_in_a_listed_bucket(path, query):
    check_request(_shipped('google_storage'), ('photos',), GET, path, _headers(), query)


@pytest.mark.parametrize(
    'method, path, query, code',
    [
        # another bucket, or the bucket's own settings
        (GET, '/storage/v1/b/other/o', '', 'request_not_allowed'),
        (GET, '/storage/v1/b/photos', '', 'request_not_allowed'),
        (GET, '/storage/v1/b/photos/iam', '', 'request_not_allowed'),
        # nothing written
        (DELETE, '/storage/v1/b/photos/o/a', '', 'request_not_allowed'),
        (POST, '/upload/storage/v1/b/photos/o', 'uploadType=media&name=a', 'request_not_allowed'),
        # media only with alt=media, and no query name off the list
        (GET, '/download/storage/v1/b/photos/o/a', '', 'request_not_allowed'),
        (GET, '/storage/v1/b/photos/o/a', 'fields=acl', 'request_not_allowed'),
        # the download with its media selector, and a query name its rule does not list
        (GET, '/download/storage/v1/b/photos/o/a', 'alt=media&fields=acl', 'request_not_allowed'),
        # a name that climbs out of the bucket, or a bucket segment that is no bucket
        (GET, '/storage/v1/b/photos/o/..%2F..%2Fother%2Fo%2Fk', '', 'object_name_refused'),
        (GET, '/storage/v1/b/photos%2Fo/o/k', '', 'object_name_refused'),
    ],
)
def test_google_storage_refuses_anything_else(method, path, query, code):
    with pytest.raises(Refused) as refused:
        check_request(_shipped('google_storage'), ('photos',), method, path, _headers(), query)
    assert refused.value.code == code


@pytest.mark.parametrize('name', ['s3', 'azure_blob'])
@pytest.mark.parametrize('path', ['/photos//x', '/photos/./x', '/photos/../photos/x', '/photos/%2Fx', '/photos/a/../b'])
def test_a_key_that_starts_with_a_slash_or_a_dot_now_passes_allow_0(name, path):
    # Before R261 allow[0] was ^/($scopes)/[^/]: a key starting with "/" (an empty
    # segment) was refused by it, and a dot segment by path_ambiguity; now ^/($scopes)/.
    before = _rules(allow=[{'url': '^/($scopes)/[^/]'}], scoped=True)
    if path.startswith('/photos//') or path.startswith('/photos/./') or path.startswith('/photos/../'):
        assert not _permits(before, GET, path, targets=('photos',)) or path_ambiguity(path) is not None
    if path == '/photos/../photos/x':
        # it climbs out of the bucket and back: refused all the same
        with pytest.raises(Refused):
            check_request(_shipped(name), ('photos',), GET, path, _headers())
        return
    check_request(_shipped(name), ('photos',), GET, path, _headers())


def test_a_bucket_the_grant_does_not_hold_is_named_never_the_list():
    # a tool's caller (often a model) chose the bucket: the refusal says which, so it can choose another; a
    # per-call node's grant is the connection's whole list, so the connection does not list it
    with pytest.raises(Refused) as refused:
        check_request(_shipped('s3'), ('photos', 'secret-list'), GET, '/other/k', _headers(), whole_list=True)
    message = str(refused.value)
    assert 'connection does not list "other"' in message and 'photos' not in message and 'secret-list' not in message
    with pytest.raises(Refused) as refused:
        check_request(_shipped('azure_blob'), ('photos',), GET, '/%24web/index.html', _headers(), whole_list=True)
    assert 'does not list "$web"' in str(refused.value)


def test_a_bucket_outside_a_configured_nodes_own_targets_is_named_as_the_nodes():
    # a node whose configuration names its buckets: its connection may well list "other", so the refusal
    # says the node is not set to reach it, never that the connection does not list it
    with pytest.raises(Refused) as refused:
        check_request(_shipped('s3'), ('photos',), GET, '/other/k', _headers())
    message = str(refused.value)
    assert 'This node is not set to reach "other"' in message and 'does not list' not in message


@pytest.mark.parametrize(
    'name, method, path, query, headers',
    [
        # S3: DeleteBucket, PutBucketPolicy, DeletePublicAccessBlock, through an object-level allow
        ('s3', DELETE, '/photos/a/..', '', {}),
        ('s3', PUT, '/photos/./', 'policy', {}),
        ('s3', DELETE, '/photos/a/..', 'publicAccessBlock', {}),
        ('s3', DELETE, '/photos//', '', {}),
        ('s3', DELETE, '/photos/a//..', '', {}),
        ('s3', DELETE, '/photos/a/%2E%2E', '', {}),
        # Azure: Delete Container, Set Container ACL with public access
        ('azure_blob', DELETE, '/photos/a/..', 'restype=container', {}),
        ('azure_blob', PUT, '/photos/./', 'restype=container&comp=acl', {'x_ms_blob_public_access': 'container'}),
    ],
)
def test_a_name_that_reads_back_to_its_bucket_never_reaches_the_buckets_own_requests(
    name, method, path, query, headers
):
    # Before R261 path_ambiguity refused dot and empty segments; a name may hold them now, but one that names no
    # object is refused, so an object-level allow (^/($scopes)/.) never reaches DeleteBucket or Set Container ACL
    with pytest.raises(Refused) as refused:
        check_request(_shipped(name), ('photos',), method, path, _headers(**headers), query)
    assert refused.value.code == 'object_name_refused' and 'reads back to its bucket' in str(refused.value)


def test_an_allow_rule_holds_on_every_structural_reading_as_well_as_on_the_raw_path():
    # an object-level allow on a type with object paths: raw /b/x/../y matches, and so must /b/y
    rules = _rules(allow=[{'url': '^/($scopes)/x(/|$)'}], scoped=True)
    assert rules.matcher(('b',)).permits(GET, '/b/x/a', _headers(), [], (), ())
    # raw matches ^/b/x, but a router resolves it to /b/y: not allowed
    assert not rules.matcher(('b',)).permits(GET, '/b/x/../y', _headers(), [], (), ('/b/y',))
    # an escaped dot segment is a dot segment to a router that decodes first: a narrower allow holds against it
    narrow = parse_type(
        'acme',
        bearer(
            'https://store.example.com',
            names=('apikey',),
            scoped=True,
            allow=[{'url': '^/($scopes)/x(/|$)'}],
            objectPaths=['/{scope}/{object*}'],
        ),
    )
    check_request(narrow, ('b',), GET, '/b/x/a', _headers())
    for path in ('/b/x/%2E%2E/y', '/b/x/%2e%2e/y', '/b/x/%252E%252E/y', '/b/x/.%2E/y', '/b/x/%2E./y'):
        with pytest.raises(Refused):
            check_request(narrow, ('b',), GET, path, _headers())
    # Cloud Storage's one-segment name keeps its %2F escaped in the structural reading, so it still matches
    gcs = _shipped('google_storage')
    check_request(gcs, ('photos',), GET, '/storage/v1/b/photos/o/a%2F..%2Fb.txt', _headers())


MICROSOFT = _shared_rules('microsoft')

#: A drive's item path, as Graph takes one: the path between ":" and ":".
DRIVE = '/v1.0/sites/contoso.sharepoint.com,1,2/drive'


@pytest.mark.parametrize(
    'method, path, query, permitted',
    [
        # the sites, a site, its drives
        (GET, '/v1.0/sites', '$select=id,displayName,name', True),
        (GET, '/v1.0/sites/', 'select=id', True),
        (GET, '/v1.0/sites/contoso.sharepoint.com,1,2', '', True),
        (GET, '/v1.0/sites/contoso.sharepoint.com,1,2/drives', '', True),
        # items by id and by path, with the suffixes msservices uses and the query options on the list
        (GET, f'{DRIVE}/items/01ABC', '&$select=createdDateTime,size', True),
        (GET, f'{DRIVE}/items/01ABC/content', '', True),
        (GET, f'{DRIVE}/root:/docs/a.txt:/children', '$filter=startswith(name,%27a%27)&$select=id', True),
        (PUT, f'{DRIVE}/root:/docs/a.txt:/content', '', True),
        (POST, f'{DRIVE}/root:/docs/big.bin:/createUploadSession', '', True),
        (GET, f'{DRIVE}/root/delta', 'token=latest', True),
        (GET, f'{DRIVE}/root/delta', '$deltatoken=abc&$top=200', True),
        (GET, f'{DRIVE}/items/01ABC/children', '$skiptoken=xyz', True),
        # expansion reaches what the paths do not: in either spelling, beside allowed options too
        (GET, f'{DRIVE}/items/01ABC', '$expand=permissions', False),
        (GET, f'{DRIVE}/items/01ABC', 'expand=versions', False),
        (GET, f'{DRIVE}/items/01ABC', '$select=id&$expand=listItem', False),
        (GET, '/v1.0/sites/contoso.sharepoint.com,1,2', '$expand=lists', False),
        # an option off the list
        (GET, f'{DRIVE}/items/01ABC', '$format=json', False),
        # what no path rule takes: a batch, the signed-in user, other users, sharing, copies, versions
        (POST, '/v1.0/$batch', '', False),
        (GET, '/v1.0/me', '', False),
        (GET, '/v1.0/users', '', False),
        (POST, f'{DRIVE}/items/01ABC/invite', '', False),
        (POST, f'{DRIVE}/items/01ABC/createLink', '', False),
        (POST, f'{DRIVE}/items/01ABC/copy', '', False),
        (GET, f'{DRIVE}/items/01ABC/versions', '', False),
        (GET, f'{DRIVE}/items/01ABC/permissions', '', False),
        # an escaped ":" ending an item path early, to reach an action
        (POST, f'{DRIVE}/root:/docs%3A/invite', '', False),
        # another API version
        (GET, '/beta/sites', '', False),
    ],
)
def test_microsoft_reaches_sites_drives_and_items_with_listed_query_options_only(method, path, query, permitted):
    assert _permits(MICROSOFT, method, path, query=query) is permitted


# ==== The API-key tool types (R290) =====================================================

#: Each type's node calls (method, path, query), every one allowed, and calls its rules refuse.
API_KEY_TOOLS = {
    'exa': (
        [(POST, '/search', '')],
        [(GET, '/search'), (POST, '/contents'), (POST, '/search/'), (POST, '/v1/search')],
    ),
    'tavily': (
        [(POST, '/search', '')],
        [(GET, '/search'), (POST, '/extract'), (POST, '/crawl')],
    ),
    'crustdata': (
        [(POST, '/company/search', ''), (POST, '/person/search', '')],
        [(GET, '/company/search'), (POST, '/company/enrich'), (POST, '/screener/company/search'), (POST, '/search')],
    ),
    'firecrawl': (
        [(POST, '/v2/scrape', ''), (POST, '/v2/map', '')],
        [(GET, '/v2/crawl'), (POST, '/v2/crawl'), (POST, '/v2/extract'), (GET, '/v2/scrape'), (POST, '/v1/scrape')],
    ),
    'apify': (
        [
            (POST, '/v2/actors/apify~web-scraper/runs', ''),
            (GET, '/v2/actors/apify~web-scraper', ''),
            (GET, '/v2/actor-runs/HG7ML7M8z78YcAPEB', 'waitForFinish=60'),
            (GET, '/v2/actor-runs/HG7ML7M8z78YcAPEB/log', 'stream=1&download=1'),
            (GET, '/v2/datasets/WkzbQMuFYuamGv3YF/items', 'clean=true&offset=0&limit=1000&format=json'),
        ],
        [
            (DELETE, '/v2/actors/x'),
            (PUT, '/v2/actors/x'),
            (GET, '/v2/users/me'),
            (GET, '/v2/actors'),
            (POST, '/v2/actor-runs/x/abort'),
            (POST, '/v2/actor-runs/x/resurrect'),
            (GET, '/v2/key-value-stores/x/records/INPUT'),
            (PUT, '/v2/datasets/x/items'),
            (DELETE, '/v2/datasets/x'),
        ],
    ),
    'reducto': (
        [(POST, '/upload', ''), (POST, '/parse', '')],
        [(POST, '/extract'), (POST, '/split'), (GET, '/parse'), (GET, '/job/x')],
    ),
    'twelvelabs': (
        [
            (POST, '/v1.3/assets', ''),
            (POST, '/v1.3/analyze', ''),
            (GET, '/v1.3/assets/6634d4b8', ''),
            (DELETE, '/v1.3/assets/6634d4b8', ''),
        ],
        [
            # the index and task calls the node no longer makes (R305)
            (POST, '/v1.3/indexes'),
            (POST, '/v1.3/tasks'),
            (GET, '/v1.3/tasks/6634d4b8'),
            (DELETE, '/v1.3/indexes/6634d4b8'),
            (GET, '/v1.3/assets'),
            (PUT, '/v1.3/assets/x'),
            (POST, '/v1.3/search'),
            (POST, '/v1x3/assets'),  # the version's "." is a dot, never "any character"
            (POST, '/v1.2/assets'),
        ],
    ),
    'bland': (
        [
            (POST, '/v1/calls', ''),
            (GET, '/v1/calls/c-1234', ''),
            (POST, '/v1/calls/c-1234/analyze', ''),
        ],
        [(GET, '/v1/calls'), (POST, '/v1/calls/c-1234/stop'), (DELETE, '/v1/calls/c-1234'), (GET, '/v1/me')],
    ),
    'v0': (
        [(POST, '/v1/chats', ''), (POST, '/v1/chats/abc/messages', '')],
        [(GET, '/v1/chats'), (GET, '/v1/chats/abc'), (DELETE, '/v1/chats/abc'), (POST, '/v1/projects')],
    ),
    # 342's conversions: each node's calls, and the neighbours its rules refuse
    'deepl': (
        [(POST, '/v2/translate', ''), (POST, '/v2/write/rephrase', '')],
        [
            (GET, '/v2/translate'),
            (POST, '/v2/translate/'),
            (POST, '/v2/document'),
            (POST, '/v2/glossaries'),
            (GET, '/v2/usage'),
            (POST, '/v2/write'),
            (POST, '/v2/write/rephrase/x'),
            (POST, '/v1/translate'),
        ],
    ),
    'landing_ai': (
        [(POST, '/v1/ade/parse', ''), (POST, '/v1/ade/extract', '')],
        [
            (GET, '/v1/ade/parse'),
            (POST, '/v1/ade/parse/jobs'),
            (GET, '/v1/ade/parse/jobs/j-1'),
            (POST, '/v1/ade/split'),
            (POST, '/v1/tools/agentic-document-analysis'),
            (POST, '/v2/ade/parse'),
        ],
    ),
    'llamaparse': (
        [
            (POST, '/api/parsing/upload', ''),
            (GET, '/api/parsing/job/j-1', ''),
            (GET, '/api/parsing/job/j-1/result/text', ''),
            (GET, '/api/parsing/job/j-1/result/markdown', ''),
            (GET, '/api/parsing/job/j-1/result/json', ''),
            (GET, '/api/parsing/job/j-1/result/structured', ''),
        ],
        [
            (GET, '/api/parsing/upload'),
            (POST, '/api/parsing/job/j-1'),
            (DELETE, '/api/parsing/job/j-1'),
            (GET, '/api/parsing/job/j-1/details'),
            (GET, '/api/parsing/job/j-1/result/raw'),
            (GET, '/api/parsing/job/j-1/result/image/page-1.png'),
            (GET, '/api/parsing/job'),
            (GET, '/api/v1/projects'),
            (POST, '/api/v1/files'),
        ],
    ),
    'notion': (
        [
            (POST, '/v1/search', ''),
            (GET, '/v1/databases/d-1', ''),
            (GET, '/v1/data_sources/ds-1', ''),
            (POST, '/v1/data_sources/ds-1/query', ''),
            (GET, '/v1/pages/p-1', ''),
            (POST, '/v1/pages', ''),
            (PATCH, '/v1/pages/p-1', ''),
            (GET, '/v1/blocks/b-1/children', 'page_size=100&start_cursor=c-1'),
            (PATCH, '/v1/blocks/b-1/children', ''),
        ],
        [
            (GET, '/v1/search'),
            # the query endpoint the data sources replaced
            (POST, '/v1/databases/d-1/query'),
            (PATCH, '/v1/databases/d-1'),
            (DELETE, '/v1/pages/p-1'),
            (GET, '/v1/pages'),
            (GET, '/v1/pages/p-1/properties/title'),
            (GET, '/v1/blocks/b-1'),
            (DELETE, '/v1/blocks/b-1'),
            (POST, '/v1/blocks/b-1/children'),
            (GET, '/v1/users'),
            (POST, '/v1/comments'),
            (GET, '/v2/pages/p-1'),
        ],
    ),
    # the raw request tool: every path on the API, by every method the API takes and no other
    'gohighlevel': (
        [
            (GET, '/contacts/c-1', ''),
            (GET, '/contacts/', 'locationId=l-1&limit=20'),
            (HEAD, '/contacts/c-1', ''),
            (POST, '/contacts/', ''),
            (PUT, '/contacts/c-1', ''),
            (PATCH, '/opportunities/o-1', ''),
            (DELETE, '/contacts/c-1/tags', ''),
            (GET, '/', ''),
        ],
        [(OPTIONS, '/contacts/c-1'), ('TRACE', '/contacts/c-1'), (GET, 'contacts/c-1')],
    ),
    # tool_http_request's generic server: every path, by the seven methods the node offers and no other
    'http': (
        [
            (GET, '/users/1', ''),
            (GET, '/search', 'q=rocket&page=2'),
            (HEAD, '/users/1', ''),
            (POST, '/users', ''),
            (PUT, '/users/1', ''),
            (PATCH, '/users/1', ''),
            (DELETE, '/users/1', ''),
            (OPTIONS, '/users', ''),
            (GET, '/', ''),
        ],
        [('TRACE', '/users/1'), ('CONNECT', '/users/1'), (GET, 'users/1')],
    ),
    'cognee': (
        [
            (POST, '/api/v1/remember', ''),
            (POST, '/api/v1/recall', ''),
            (GET, '/api/v1/datasets', ''),
            (GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=cognify_pipeline'),
        ],
        [
            (GET, '/api/v1/remember'),
            (GET, '/api/v1/recall'),
            (POST, '/api/v1/add'),
            (POST, '/api/v1/cognify'),
            (POST, '/api/v1/search'),
            (POST, '/api/v1/datasets'),
            (DELETE, '/api/v1/datasets'),
            (DELETE, '/api/v1/datasets/d-1'),
            (GET, '/api/v1/datasets/d-1/data'),
            # its status with no pipeline named: the rule's query names the cognify pipeline
            (GET, '/api/v1/datasets/status'),
            (GET, '/api/v1/users/me'),
            (POST, '/api/v2/recall'),
        ],
    ),
    'xtrace': (
        [
            (POST, '/v1/memories', ''),
            (POST, '/v1/memories', 'wait=true'),
            (POST, '/v1/memories/search', ''),
            (GET, '/v1/memories/jobs/j-1', ''),
        ],
        [
            (GET, '/v1/memories'),
            (GET, '/v1/memories/m-1'),
            (DELETE, '/v1/memories/m-1'),
            (GET, '/v1/memories/search'),
            (GET, '/v1/memories/jobs'),
            (POST, '/v1/memories/jobs/j-1'),
            (DELETE, '/v1/memories/jobs/j-1'),
            (GET, '/v1/orgs'),
            (POST, '/v2/memories'),
        ],
    ),
}

#: Each type's rules, read from the file the engine parses.
API_KEY_TOOL_RULES = {name: _shared_rules(name) for name in API_KEY_TOOLS}


@pytest.mark.parametrize(
    'name, method, path, query',
    [(name, *call) for name, (allowed, _) in API_KEY_TOOLS.items() for call in allowed],
)
def test_an_api_key_tool_type_allows_each_call_its_node_makes_with_any_query(name, method, path, query):
    assert path_ambiguity(path) is None
    assert _permits(API_KEY_TOOL_RULES[name], method, path, query=query)


@pytest.mark.parametrize(
    'name, method, path',
    [(name, *call) for name, (_, refused) in API_KEY_TOOLS.items() for call in refused],
)
def test_an_api_key_tool_type_refuses_a_path_or_method_it_does_not_list(name, method, path):
    assert not _permits(API_KEY_TOOL_RULES[name], method, path)


@pytest.mark.parametrize(
    'name, method, path',
    [
        ('v0', POST, '/v1/chats/abc/../x'),
        # a dot segment the rule's [^/]+ would take: only the ambiguity check stands between it and the upstream
        ('v0', POST, '/v1/chats/../messages'),
        ('bland', GET, '/v1/calls/..'),
        ('apify', GET, '/v2/actors/%2e%2e'),
        ('twelvelabs', GET, '/v1.3/assets/.'),
        ('llamaparse', GET, '/api/parsing/job/..'),
        ('notion', GET, '/v1/pages/%2E%2E'),
        ('notion', PATCH, '/v1/blocks/../children'),
        ('xtrace', GET, '/v1/memories/jobs/.'),
        ('gohighlevel', GET, '/contacts/../oauth/token'),
        ('http', GET, '/users/../admin'),
    ],
)
def test_an_api_key_tool_path_with_a_dot_segment_is_refused_before_any_rule(name, method, path):
    assert path_ambiguity(path) == 'a dot segment'


def test_a_dot_segment_the_tool_rules_alone_would_take_is_why_the_ambiguity_check_runs_first():
    # Pinned: [^/]+ matches "..", so the rules by themselves would let these through
    assert _permits(API_KEY_TOOL_RULES['v0'], POST, '/v1/chats/../messages')
    assert _permits(API_KEY_TOOL_RULES['bland'], GET, '/v1/calls/..')
    # and the brief's own example matches no rule either way
    assert not _permits(API_KEY_TOOL_RULES['v0'], POST, '/v1/chats/abc/../x')


@pytest.mark.parametrize(
    'path, reason',
    [
        ('/contacts/../oauth/token', 'dot segment'),
        ('/contacts/%2e%2e/oauth/token', 'dot segment'),
        ('/contacts/c-1%2F..%2Foauth', 'escaped'),
        ('/contacts\\..\\oauth', 'backslash'),
        ('//evil.example.com/x', 'empty segment'),
        ('/contacts/c-1%zz', 'starts no escape'),
    ],
)
def test_gohighlevel_takes_every_path_so_only_the_ambiguity_check_stands_before_a_traversal(path, reason):
    # Pinned: "^/" admits whatever the raw request tool sends, these among them
    assert _permits(API_KEY_TOOL_RULES['gohighlevel'], GET, path)
    found = path_ambiguity(path)
    assert found is not None and reason in found


@pytest.mark.parametrize(
    'name, method, path, query, permitted',
    [
        # cognee's status poll: its datasets and the cognify pipeline, nothing else
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=cognify_pipeline', True),
        ('cognee', GET, '/api/v1/datasets/status', 'pipeline=cognify_pipeline&dataset=d-1&dataset=d-2', True),
        ('cognee', GET, '/api/v1/datasets/status', 'pipeline=cognify_pipeline', True),
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1', False),
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=memify_pipeline', False),
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=Cognify_pipeline', False),
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=cognify_pipeline_x', False),
        ('cognee', GET, '/api/v1/datasets/status', 'pipeline=cognify_pipeline&pipeline=memify_pipeline', False),
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=cognify_pipeline&user=u-1', False),
        ('cognee', GET, '/api/v1/datasets/status', 'dataset=d-1&pipeline=cognify_pipeline&datasets', False),
        # xtrace's memory written: ?wait, in any case, or no query at all; never another parameter
        ('xtrace', POST, '/v1/memories', '', True),
        ('xtrace', POST, '/v1/memories', 'wait=true', True),
        ('xtrace', POST, '/v1/memories', 'WAIT=true', True),
        ('xtrace', POST, '/v1/memories', 'wait=true&org_id=org_other', False),
        ('xtrace', POST, '/v1/memories', 'async', False),
        ('xtrace', POST, '/v1/memories', 'waits=true', False),
    ],
)
def test_an_api_key_tool_types_query_rule_admits_its_nodes_parameters_only(name, method, path, query, permitted):
    assert _permits(API_KEY_TOOL_RULES[name], method, path, query=query) is permitted


# ==== The third nodes delivery's types ==================================================

PATCH = 'PATCH'

#: Each unscoped type's node calls (method, path, query), every one allowed, and close neighbours its
#: rules refuse (method, path, query).
THIRD_DELIVERY = {
    # store_elasticsearch (elasticsearch-py 8.19.3), each call on one index its path names
    'elasticsearch': (
        [
            (GET, '/', ''),
            (GET, '/_security/_authenticate', ''),
            (HEAD, '/docs', ''),
            (PUT, '/docs', ''),
            (DELETE, '/docs', ''),
            (POST, '/docs/_count', ''),
            (POST, '/docs/_search', ''),
            (POST, '/docs/_search', 'scroll=5m'),
            (POST, '/docs/_doc', 'refresh=false'),
            (POST, '/docs/_delete_by_query', 'wait_for_completion=true'),
            (POST, '/docs/_update_by_query', 'wait_for_completion=true'),
            (PUT, '/_bulk', ''),
            (POST, '/_search/scroll', ''),
            (DELETE, '/_search/scroll', ''),
        ],
        [
            # a wildcard, a list, every index, or none named
            (POST, '/logs-*/_search', ''),
            (POST, '/docs,secrets/_search', ''),
            (POST, '/_all/_search', ''),
            (POST, '/_search', ''),
            (DELETE, '/_all', ''),
            # a hidden or system index
            (POST, '/.security-7/_search', ''),
            (HEAD, '/.kibana', ''),
            # the cluster, its nodes, security and snapshots
            (PUT, '/_cluster/settings', ''),
            (GET, '/_cat/indices', ''),
            (POST, '/_security/api_key', ''),
            (PUT, '/_snapshot/repo', ''),
            (GET, '/_nodes', ''),
            # an index's settings, mapping or aliases, a document by id, every scroll cleared
            (PUT, '/docs/_settings', ''),
            (PUT, '/docs/_mapping', ''),
            (POST, '/_aliases', ''),
            (DELETE, '/docs/_doc/1', ''),
            (DELETE, '/_search/scroll/_all', ''),
            # a query name its rule does not list
            (POST, '/docs/_search', 'q=*'),
            (POST, '/docs/_doc', 'pipeline=x'),
            # the right path by another method: bulk is PUT, count and search POST, an index never read
            (POST, '/_bulk', ''),
            (GET, '/docs/_count', ''),
            (GET, '/docs/_search', ''),
            (GET, '/docs', ''),
        ],
    ),
    # PR N1's: store_elasticsearch's OpenSearch client (opensearch-py 3.2.0) on its connection,
    # each call on one index its path names; a vector document indexed by its objectId.chunkId
    'opensearch': (
        [
            (GET, '/', ''),
            (GET, '/_plugins/_security/authinfo', ''),
            (HEAD, '/docs', ''),
            (PUT, '/docs', ''),
            (DELETE, '/docs', ''),
            (GET, '/docs/_mapping', ''),
            (POST, '/docs/_search', ''),
            (POST, '/docs/_search', 'scroll=1m&size=500'),
            (POST, '/docs/_doc', 'refresh=false'),
            (PUT, '/docs/_doc/3f2a9c.0', 'refresh=false'),
            (POST, '/_search/scroll', ''),
            (DELETE, '/_search/scroll', ''),
        ],
        [
            # a wildcard, a list, every index, or none named
            (POST, '/logs-*/_search', ''),
            (POST, '/docs,secrets/_search', ''),
            (POST, '/_all/_search', ''),
            (POST, '/_search', ''),
            (DELETE, '/_all', ''),
            # a hidden or system index
            (POST, '/.opendistro_security/_search', ''),
            (HEAD, '/.kibana', ''),
            (PUT, '/.plugins-ml-config', ''),
            # bulk, which the node never sends, by either method
            (PUT, '/_bulk', ''),
            (POST, '/_bulk', ''),
            (POST, '/docs/_bulk', ''),
            # the cluster, its nodes, the security plugin's other calls and snapshots
            (PUT, '/_cluster/settings', ''),
            (GET, '/_cat/indices', ''),
            (GET, '/_plugins/_security/api/internalusers', ''),
            (PUT, '/_plugins/_security/api/internalusers/admin', ''),
            (PUT, '/_snapshot/repo', ''),
            (GET, '/_nodes', ''),
            # an index's settings, mapping or aliases changed; a document read or deleted by id
            (PUT, '/docs/_settings', ''),
            (PUT, '/docs/_mapping', ''),
            (POST, '/_aliases', ''),
            (GET, '/docs/_doc/1', ''),
            (DELETE, '/docs/_doc/1', ''),
            (POST, '/docs/_doc/1', ''),
            (DELETE, '/_search/scroll/_all', ''),
            # a query name its rule does not list
            (POST, '/docs/_search', 'q=*'),
            (POST, '/docs/_search', '_source=secret'),
            (POST, '/docs/_doc', 'pipeline=x'),
            (PUT, '/docs/_doc/1', 'pipeline=x'),
            # the right path by another method: count and delete by query never sent, an index never read
            (POST, '/docs/_count', ''),
            (POST, '/docs/_delete_by_query', ''),
            (GET, '/docs/_search', ''),
            (GET, '/docs', ''),
        ],
    ),
    # tool_github on a personal access token: a repository by name or by id, its owner's, the token's user
    'github': (
        [
            (GET, '/repos/o/r', ''),
            (GET, '/repositories/42', ''),
            (GET, '/repos/o/r/contents/src/a.py', 'ref=main'),
            (PUT, '/repos/o/r/contents/a.md', ''),
            (DELETE, '/repos/o/r/contents/a.md', ''),
            (GET, '/repos/o/r/git/trees/abc123', 'recursive=1'),
            (GET, '/repos/o/r/git/blobs/abc123', ''),
            (GET, '/repos/o/r/issues', 'state=open&labels=bug&per_page=30&page=2'),
            (POST, '/repos/o/r/issues', ''),
            (PATCH, '/repos/o/r/issues/7', ''),
            (POST, '/repos/o/r/issues/7/comments', ''),
            (PUT, '/repos/o/r/issues/7/lock', ''),
            (GET, '/repos/o/r/pulls/3', ''),
            (POST, '/repos/o/r/pulls/3/requested_reviewers', ''),
            (DELETE, '/repos/o/r/pulls/3/requested_reviewers', ''),
            (POST, '/repos/o/r/pulls/3/reviews', ''),
            (PUT, '/repos/o/r/pulls/3/reviews/9', ''),
            (PATCH, '/repos/o/r/releases/11', ''),
            (GET, '/repos/o/r/actions/workflows', ''),
            (GET, '/repos/o/r/actions/workflows/ci.yml/timing', ''),
            (POST, '/repos/o/r/actions/workflows/ci.yml/dispatches', ''),
            (PUT, '/repos/o/r/actions/workflows/ci.yml/disable', ''),
            # a slashed ref resolved to its commit first
            (GET, '/repos/o/r/commits/feature/x', 'per_page=1'),
            # a renamed repository, followed where GitHub redirects it
            (GET, '/repositories/42/issues/7', ''),
            (GET, '/orgs/acme/repos', ''),
            (POST, '/orgs/acme/invitations', ''),
            (GET, '/user', ''),
            (GET, '/user/repos', ''),
            (GET, '/users/octo/repos', ''),
            (GET, '/search/code', 'q=x+repo:o/r'),
            (POST, '/graphql', ''),
        ],
        [
            # the App's calls, never on a connection
            (GET, '/app', ''),
            (GET, '/installation/repositories', ''),
            (GET, '/repos/o/r/installation', ''),
            (POST, '/app/installations/1/access_tokens', ''),
            # a repository deleted or changed, its hooks, keys and collaborators
            (DELETE, '/repos/o/r', ''),
            (PATCH, '/repos/o/r', ''),
            (POST, '/repos/o/r/hooks', ''),
            (GET, '/repos/o/r/keys', ''),
            (PUT, '/repos/o/r/collaborators/u', ''),
            # a number that is none, a method its rule does not list, a query name off its list
            (GET, '/repos/o/r/issues/abc', ''),
            (GET, '/repositories/abc', ''),
            (DELETE, '/repos/o/r/issues/7/lock', ''),
            (GET, '/repos/o/r/contents/a.md', 'ref=main&x=1'),
            # the user's keys, an org's members, another search, graphql read by GET
            (GET, '/user/keys', ''),
            (GET, '/orgs/acme/members', ''),
            (GET, '/search/repositories', 'q=x'),
            (GET, '/graphql', ''),
        ],
    ),
    # tool_slack's bot mode: four Web API methods under its /api client base
    'slack': (
        [
            (POST, '/api/auth.test', ''),
            (POST, '/api/chat.postMessage', ''),
            (GET, '/api/conversations.list', 'types=public_channel&limit=200&cursor=abc'),
            (GET, '/api/conversations.history', 'channel=C1&limit=10&oldest=1&latest=2&cursor=x'),
        ],
        [
            (GET, '/api/auth.test', ''),
            (POST, '/api/chat.delete', ''),
            (POST, '/api/files.upload', ''),
            (POST, '/api/conversations.list', ''),
            (GET, '/api/users.list', ''),
            (POST, '/api/apps.connections.open', ''),
            # the method's "." is a dot, never "any character"; and no method outside the client base
            (POST, '/api/chatXpostMessage', ''),
            (POST, '/auth.test', ''),
            # a query name off the list: the token never rides in a query
            (GET, '/api/conversations.list', 'token=xoxb-1'),
        ],
    ),
    # PR N1: aparavi_aql's client, a query run and a query validated on the AQL query endpoint
    'aparavi': (
        [
            (POST, '/server/api/v3/database/query', ''),
            (
                GET,
                '/server/api/v3/database/query',
                'select=SELECT+name+FROM+STORE&options=%7B%22validate%22%3A+true%7D',
            ),
            (GET, '/server/api/v3/database/query', 'select=SELECT%20name%20FROM%20STORE%20LIMIT%201'),
        ],
        [
            # another method on the endpoint, a neighbour of it, or another part of the server's API
            (DELETE, '/server/api/v3/database/query', ''),
            (PUT, '/server/api/v3/database/query', ''),
            (POST, '/server/api/v3/database/query/x', ''),
            (POST, '/server/api/v3/database/queryx', ''),
            (POST, '/server/api/v3/database', ''),
            (GET, '/server/api/v3/users', ''),
            (POST, '/server/api/v4/database/query', ''),
            (POST, '/api/v3/database/query', ''),
            # a query name the validate call never sends
            (GET, '/server/api/v3/database/query', 'select=x&format=csv'),
        ],
    ),
    # tool_oura: read-only GETs under its /v2 client base: the personal info, a collection it knows by name
    # (by date, datetime or Oura's next_token), and one document of a collection with per-document reads
    'oura': (
        [
            (GET, '/v2/usercollection/personal_info', ''),
            (GET, '/v2/usercollection/daily_sleep', 'start_date=2026-07-01&end_date=2026-07-08'),
            (GET, '/v2/usercollection/heartrate', 'start_datetime=2026-07-01T00%3A00%3A00%2B00%3A00&end_datetime=x'),
            (GET, '/v2/usercollection/vO2_max', 'next_token=page-2'),
            (GET, '/v2/usercollection/ring_configuration', ''),
            (GET, '/v2/usercollection/workout/doc-1', ''),
            (GET, '/v2/usercollection/sleep/a%3Ab', ''),
        ],
        [
            # any method but GET: the node writes nothing
            (POST, '/v2/usercollection/daily_sleep', ''),
            (DELETE, '/v2/usercollection/workout/doc-1', ''),
            # a collection the node does not read (the deprecated tag), another casing, a webhook subscription
            (GET, '/v2/usercollection/tag', ''),
            (GET, '/v2/usercollection/vo2_max', ''),
            (GET, '/v2/webhook/subscription', ''),
            # a document of a collection with no per-document read, and a path past the document
            (GET, '/v2/usercollection/heartrate/doc-1', ''),
            (GET, '/v2/usercollection/workout/doc-1/x', ''),
            # the personal info as a list, a query name off the list, and Oura's OAuth token exchange
            (GET, '/v2/usercollection/personal_info/x', ''),
            (GET, '/v2/usercollection/daily_sleep', 'access_token=t'),
            (POST, '/oauth/token', ''),
            # no path outside the client base
            (GET, '/usercollection/personal_info', ''),
        ],
    ),
}

#: Each type's rules, read from the file the engine parses.
THIRD_DELIVERY_RULES = {name: _shared_rules(name) for name in (*THIRD_DELIVERY, 'microsoft_users')}


@pytest.mark.parametrize(
    'name, method, path, query',
    [(name, *call) for name, (allowed, _) in THIRD_DELIVERY.items() for call in allowed],
)
def test_a_third_delivery_type_allows_each_call_its_node_makes(name, method, path, query):
    assert path_ambiguity(path) is None
    assert _permits(THIRD_DELIVERY_RULES[name], method, path, query=query)


@pytest.mark.parametrize(
    'name, method, path, query',
    [(name, *call) for name, (_, refused) in THIRD_DELIVERY.items() for call in refused],
)
def test_a_third_delivery_type_refuses_a_call_its_node_never_makes(name, method, path, query):
    assert not _permits(THIRD_DELIVERY_RULES[name], method, path, query=query)


@pytest.mark.parametrize(
    'name, method, path, code',
    [
        # a dot segment climbing out of the index, or an escaped "/" a router would read as two segments
        ('elasticsearch', POST, '/docs/_search/../../_cluster', 'request_not_allowed'),
        ('elasticsearch', POST, '/docs%2f_x', 'request_not_allowed'),
        ('opensearch', PUT, '/docs/_doc/..', 'request_not_allowed'),
        ('opensearch', PUT, '/docs/_doc/a%2F..%2F..%2F_cluster', 'request_not_allowed'),
        ('github', GET, '/repos/o/r/../../user/keys', 'request_not_allowed'),
        ('slack', POST, '/api/./chat.delete', 'request_not_allowed'),
        ('aparavi', POST, '/server/api/v3/database/query/../../users', 'request_not_allowed'),
        ('aparavi', POST, '/server/api/v3/database%2fquery', 'request_not_allowed'),
        ('oura', GET, '/v2/usercollection/workout/../../webhook/subscription', 'request_not_allowed'),
    ],
)
def test_a_third_delivery_path_a_router_reads_otherwise_is_refused(name, method, path, code):
    with pytest.raises(Refused) as refused:
        check_request(_shipped(name), (), method, path, _headers())
    assert refused.value.code == code


# ==== PR N1's types: guild ==============================================================

#: The guild type's rules, read from the file the engine parses.
GUILD = _shared_rules('guild')

#: Every call tool_guild makes (guild_client.py): a session started in a workspace (owner~workspace,
#: one segment), its status, and its transcript paged by limit and offset.
GUILD_CALLS = [
    (POST, '/api/workspaces/acme~ws/sessions', ''),
    (POST, '/api/workspaces/my.org~team-1/sessions', ''),
    (GET, '/api/sessions/019f9100-8c03-351a-0000-ff17deab2cba', ''),
    (GET, '/api/sessions/sess-1/events', 'limit=100&offset=0'),
    (GET, '/api/sessions/sess-1/events', 'limit=1&offset=1399'),
]

#: Close neighbours the guild type refuses: other methods, other resources, deeper paths, other query names.
GUILD_REFUSED = [
    # a session's start by another method, a workspace read or listed, the workspace's agents or triggers
    (GET, '/api/workspaces/acme~ws/sessions', ''),
    (GET, '/api/workspaces/acme~ws', ''),
    (GET, '/api/workspaces', ''),
    (POST, '/api/workspaces/acme~ws/agents', ''),
    (POST, '/api/workspaces/acme~ws/triggers', ''),
    (POST, '/api/workspaces/acme/ws/sessions', ''),
    # a session changed, cancelled or deleted, sessions listed, an event posted
    (POST, '/api/sessions/sess-1', ''),
    (DELETE, '/api/sessions/sess-1', ''),
    (GET, '/api/sessions', ''),
    (POST, '/api/sessions/sess-1/events', ''),
    (GET, '/api/sessions/sess-1/events/e-1', ''),
    # a query name the events rule does not list
    (GET, '/api/sessions/sess-1/events', 'limit=100&cursor=x'),
    # the account and its keys
    (GET, '/api/me', ''),
    (POST, '/api/keys', ''),
]


@pytest.mark.parametrize('method, path, query', GUILD_CALLS)
def test_guild_allows_each_call_tool_guild_makes(method, path, query):
    assert path_ambiguity(path) is None
    assert _permits(GUILD, method, path, query=query)


@pytest.mark.parametrize('method, path, query', GUILD_REFUSED)
def test_guild_refuses_a_call_tool_guild_never_makes(method, path, query):
    assert not _permits(GUILD, method, path, query=query)


@pytest.mark.parametrize(
    'method, path',
    [
        # a dot segment climbing out of a session, or an escaped "/" a router would read as two segments
        (GET, '/api/sessions/sess-1/../../keys'),
        (GET, '/api/sessions/sess-1%2f..%2fkeys'),
        (POST, '/api/workspaces/./acme~ws/sessions'),
    ],
)
def test_a_guild_path_a_router_reads_otherwise_is_refused(method, path):
    with pytest.raises(Refused) as refused:
        check_request(_shipped('guild'), (), method, path, _headers())
    assert refused.value.code == 'request_not_allowed'


#: The telegram source's calls and the connection's Test, as the rules see them: the path after the
#: url placement's /bot<token>, which the relay writes in front of it (allowed), and what it never
#: sends (refused).
TELEGRAM = (
    [
        (GET, '/getMe', ''),
        (GET, '/getUpdates', 'offset=5&timeout=30&limit=100'),
        (GET, '/getUpdates', ''),
        (POST, '/setWebhook', ''),
        (POST, '/deleteWebhook', ''),
        (POST, '/sendMessage', ''),
    ],
    [
        # files: getFile only leads to a download under /file/bot<token>/..., which is not offered
        (GET, '/getFile', 'file_id=f-1'),
        (GET, '/file/photos/file_1.jpg', ''),
        # other Bot API methods the node never calls
        (POST, '/sendPhoto', ''),
        (POST, '/deleteMessage', ''),
        (POST, '/setMyCommands', ''),
        (POST, '/logOut', ''),
        (POST, '/close', ''),
        (GET, '/getWebhookInfo', ''),
        # the right method by another verb, and a query name off getUpdates' list
        (GET, '/sendMessage', ''),
        (POST, '/getUpdates', ''),
        (GET, '/getUpdates', 'allowed_updates=x'),
        # a method in another case, which Telegram would take: the rules hold the node's spelling
        (POST, '/sendmessage', ''),
        # the token's own prefix again, or a method under another path
        (POST, '/bot123:ABC/sendMessage', ''),
        (POST, '/x/sendMessage', ''),
    ],
)

#: The telegram type's rules, read from the file the engine parses.
TELEGRAM_RULES = _shared_rules('telegram')


@pytest.mark.parametrize('method, path, query', TELEGRAM[0])
def test_telegram_allows_each_call_its_node_makes(method, path, query):
    assert path_ambiguity(path) is None
    assert _permits(TELEGRAM_RULES, method, path, query=query)


@pytest.mark.parametrize('method, path, query', TELEGRAM[1])
def test_telegram_refuses_a_call_its_node_never_makes(method, path, query):
    assert not _permits(TELEGRAM_RULES, method, path, query=query)


@pytest.mark.parametrize('path', ['/./sendPhoto', '/getMe/../sendPhoto', '//sendMessage'])
def test_a_telegram_path_a_router_reads_otherwise_is_refused(path):
    with pytest.raises(Refused) as refused:
        check_request(_shipped('telegram'), (), POST, path, _headers())
    assert refused.value.code == 'request_not_allowed'


#: PR N1's API-key types: the calls each one's node makes (method, path, query), and calls it never makes.
N1 = {
    # tool_masky: every call of its client under the /api client base
    'masky': (
        [
            (GET, '/api/voices', ''),
            (GET, '/api/avatars', ''),
            (GET, '/api/avatars/public', ''),
            (GET, '/api/avatars/lookup', 'user=%40alice'),
            (POST, '/api/avatars', ''),
            (PATCH, '/api/avatars/A%20b', ''),
            (POST, '/api/avatars/A1/train', ''),
            (POST, '/api/avatars/A1/voice', ''),
            (POST, '/api/avatars/A1/public', ''),
            (GET, '/api/avatars/stream-identity', ''),
            (PUT, '/api/avatars/stream-identity', ''),
            (GET, '/api/avatars/A1/images', 'avatarOwnerUserId=U1'),
            (POST, '/api/avatars/A1/images', ''),
            (POST, '/api/avatars/A1/speak', ''),
            (GET, '/api/avatars/speak/g-1', ''),
            (GET, '/api/videos/pricing', ''),
            (POST, '/api/videos/generate', ''),
            (GET, '/api/videos/v-1', ''),
            (POST, '/api/images/generate', ''),
            (POST, '/api/images/edit', ''),
            (POST, '/api/conversations', ''),
            (GET, '/api/conversations/by-slug/c-abc', ''),
            (POST, '/api/conversations/C1/turn', ''),
            (POST, '/api/conversations/C1/visibility', ''),
            (POST, '/api/conversations/C1/avatar-image', ''),
            (DELETE, '/api/conversations/C1', ''),
            (DELETE, '/api/conversations/C1/turns/T1', ''),
            (POST, '/api/conversations/C1/turns/T1/restore', ''),
            (GET, '/api/avatars/A1/agent-binding', ''),
            (PUT, '/api/avatars/A1/agent-binding', ''),
            (DELETE, '/api/avatars/A1/agent-binding', ''),
        ],
        [
            # no avatar read by id or deleted (Masky has neither), no tribes or donations
            (GET, '/api/avatars/A1', ''),
            (DELETE, '/api/avatars/A1', ''),
            (POST, '/api/tribes', ''),
            (POST, '/api/donations', ''),
            # the permanent turn purge and the binding test the node never calls
            (DELETE, '/api/conversations/C1/turns/T1/forever', ''),
            (POST, '/api/avatars/A1/agent-binding/test', ''),
            # a method its rule does not list, a query name off its list
            (POST, '/api/videos/v-1', ''),
            (PUT, '/api/voices', ''),
            (GET, '/api/avatars/lookup', 'user=a&key=x'),
            (GET, '/api/avatars/A1/images', 'other=1'),
            # nothing outside the client base
            (GET, '/voices', ''),
            (GET, '/apix/voices', ''),
        ],
    ),
}

#: Each N1 type's rules, read from the file the engine parses.
N1_RULES = {name: _shared_rules(name) for name in N1}


@pytest.mark.parametrize(
    'name, method, path, query',
    [(name, *call) for name, (allowed, _) in N1.items() for call in allowed],
)
def test_an_n1_type_allows_each_call_its_node_makes(name, method, path, query):
    assert path_ambiguity(path) is None
    assert _permits(N1_RULES[name], method, path, query=query)


@pytest.mark.parametrize(
    'name, method, path, query',
    [(name, *call) for name, (_, refused) in N1.items() for call in refused],
)
def test_an_n1_type_refuses_a_call_its_node_never_makes(name, method, path, query):
    assert not _permits(N1_RULES[name], method, path, query=query)


@pytest.mark.parametrize(
    'name, method, path, code',
    [
        # a dot segment climbing out of an avatar, or an escaped "/" a router would read as two segments
        ('masky', DELETE, '/api/avatars/A1/agent-binding/../../../conversations/C1', 'request_not_allowed'),
        ('masky', PATCH, '/api/avatars/A1%2fagent-binding', 'request_not_allowed'),
    ],
)
def test_an_n1_path_a_router_reads_otherwise_is_refused(name, method, path, code):
    with pytest.raises(Refused) as refused:
        check_request(_shipped(name), (), method, path, _headers())
    assert refused.value.code == code


# ==== PR N1's types =====================================================================

#: The git type's rules, read from the file the engine parses.
GIT_RULES = _shared_rules('git')


@pytest.mark.parametrize(
    'method, path, query',
    [
        # a fetch: the refs, then the pack, on GitHub's owner/repo with or without .git
        (GET, '/acme/tools.git/info/refs', 'service=git-upload-pack'),
        (POST, '/acme/tools.git/git-upload-pack', ''),
        (GET, '/acme/tools/info/refs', 'service=git-upload-pack'),
        # a push: the receive-pack refs, then the pack
        (GET, '/acme/tools.git/info/refs', 'service=git-receive-pack'),
        (POST, '/acme/tools.git/git-receive-pack', ''),
        # a GitLab project under nested groups, a self-hosted base path, an Azure DevOps project with a space
        (GET, '/g/s1/s2/s3/project.git/info/refs', 'service=git-upload-pack'),
        (POST, '/scm/proj/repo.git/git-upload-pack', ''),
        (POST, '/org/My%20Project/_git/repo/git-upload-pack', ''),
        # a project under GitLab's deepest groups: 20 groups, the project, a base path (22 segments)
        (POST, '/gitlab' + '/g' * 20 + '/p.git/git-receive-pack', ''),
    ],
)
def test_the_git_type_allows_each_smart_http_call_libgit2_makes(method, path, query):
    assert path_ambiguity(path) is None
    assert _permits(GIT_RULES, method, path, query=query)


@pytest.mark.parametrize(
    'method, path, query',
    [
        # the refs with no service, another service, a second query name, the service sent twice
        (GET, '/acme/tools.git/info/refs', ''),
        (GET, '/acme/tools.git/info/refs', 'service=git-upload-archive'),
        (GET, '/acme/tools.git/info/refs', 'service=git-upload-pack&x=1'),
        (GET, '/acme/tools.git/info/refs', 'service=git-upload-pack&service=other'),
        # the packs by GET, the refs by POST
        (GET, '/acme/tools.git/git-upload-pack', ''),
        (POST, '/acme/tools.git/info/refs', 'service=git-upload-pack'),
        # dumb HTTP (objects by path), LFS, the forge's web pages and REST API
        (GET, '/acme/tools.git/HEAD', ''),
        (GET, '/acme/tools.git/objects/info/packs', ''),
        (POST, '/acme/tools.git/info/lfs/objects/batch', ''),
        (GET, '/acme/tools', ''),
        (GET, '/api/v4/user', ''),
        (DELETE, '/acme/tools.git/git-receive-pack', ''),
        # no repository at all, or deeper than 24 segments
        (POST, '/git-upload-pack', ''),
        (POST, '/a' * 25 + '/git-upload-pack', ''),
        # a character outside the unreserved set in a segment
        (POST, '/acme/to%2Fols/git-upload-pack', ''),
        (POST, '/acme/to:ols/git-upload-pack', ''),
    ],
)
def test_the_git_type_refuses_every_call_libgit2_never_makes(method, path, query):
    assert not _permits(GIT_RULES, method, path, query=query)


@pytest.mark.parametrize(
    'path',
    ['/acme/../other/repo.git/git-upload-pack', '/acme/./tools.git/git-upload-pack', '/acme/%2e%2e/x/git-upload-pack'],
)
def test_a_git_path_with_a_dot_segment_is_refused_before_any_rule(path):
    # the segment class takes "." and "..", so only the ambiguity check stands between them and the upstream
    assert path_ambiguity(path) == 'a dot segment'
    with pytest.raises(Refused) as refused:
        check_request(_shipped('git'), (), POST, path, _headers())
    assert refused.value.code == 'request_not_allowed'


#: A listed user's own paths, as tool_microsoft_365 sends them in its app mode.
USER = '/v1.0/users/alice@contoso.com'


@pytest.mark.parametrize(
    'method, path, query',
    [
        # Outlook Mail
        (GET, f'{USER}/mailFolders/inbox', ''),
        (GET, f'{USER}/mailFolders/inbox/messages', '$top=25&$select=subject&$search="x"'),
        (POST, f'{USER}/sendMail', ''),
        (POST, f'{USER}/messages/AAMk/reply', ''),
        (GET, f'{USER}/messages/AAMk/attachments', '$select=name'),
        # Outlook Calendar, its paging and delta tokens mapped onto the proxy
        (GET, f'{USER}/calendarView', 'startDateTime=2026-01-01T00:00:00&endDateTime=2026-01-02T00:00:00&$top=10'),
        (GET, f'{USER}/calendarView/delta', '$deltatoken=abc'),
        (POST, f'{USER}/calendar/getSchedule', ''),
        # OneDrive, Word and Excel
        (GET, f'{USER}/drive/root:/Docs/a.docx:/content', ''),
        (PUT, f'{USER}/drive/items/01AB/content', ''),
        (GET, f'{USER}/drive/items/01AB/content', 'format=pdf'),
        # Word's PDF export: one new file under its folder's item id, in the user's own drive
        (PUT, f'{USER}/drive/items/01PARENT:/a.pdf:/content', ''),
        (PUT, f'{USER}/drive/items/01PARENT:/Q3%20report%20%28final%29.pdf:/content', ''),
        (POST, f'{USER}/drive/root:/big.bin:/createUploadSession', ''),
        (GET, f"{USER}/drive/root:/q3.xlsx:/workbook/worksheets/Sheet1/range(address='A1%3AB2')", ''),
        (GET, f'{USER}/drive/items/01AB/workbook/tables/T1/rows', '$skiptoken=x'),
        # the listed user escaped as the node may send it
        (GET, '/v1.0/users/alice%40contoso.com/drive', ''),
        # any one user's directory id (OneDrive's invite check), by name, escaped or not
        (GET, '/v1.0/users/bob%40contoso.com', '$select=id'),
        (GET, '/v1.0/users/bob@contoso.com', '$select=id'),
        # pinned: $select is that rule's one query name, but its value is not held to id (a rule's
        # query condition takes no "$" in a name), and a request with no query passes too
        (GET, '/v1.0/users/bob@contoso.com', '$select=displayName'),
        (GET, '/v1.0/users/bob@contoso.com', ''),
        # a principal name as the invite check escapes it, a guest's included
        (GET, '/v1.0/users/alice@contoso.com', '$select=id'),
        (GET, '/v1.0/users/alice%40contoso.com', '$select=id'),
        (GET, '/v1.0/users/bob_example.com%23EXT%23%40contoso.onmicrosoft.com', '$select=id'),
    ],
)
def test_microsoft_users_reaches_the_users_listed_and_one_users_id(method, path, query):
    assert _permits(THIRD_DELIVERY_RULES['microsoft_users'], method, path, ('alice@contoso.com',), query=query)


@pytest.mark.parametrize(
    'method, path, query',
    [
        # a user the connection does not list
        (GET, '/v1.0/users/mallory@contoso.com/drive', ''),
        (GET, '/v1.0/users/mallory@contoso.com/mailFolders/inbox/messages', ''),
        # a listing of users, in any spelling: the delta function with or without its parentheses
        # or namespace, the count, escaped or not, a function call, and a bare word (no "@": no
        # principal name)
        (GET, '/v1.0/users', ''),
        (GET, '/v1.0/users/delta', ''),
        (GET, '/v1.0/users/delta', '$select=displayName,mail'),
        (GET, '/v1.0/users/delta()', '$select=id'),
        (GET, '/v1.0/users/microsoft.graph.delta', '$select=id'),
        (GET, '/v1.0/users/microsoft.graph.delta()', '$select=id'),
        (GET, '/v1.0/users/%64elta', '$select=id'),
        (GET, '/v1.0/users/$count', ''),
        (GET, '/v1.0/users/%24count', '$select=id'),
        (GET, '/v1.0/users/a@b(c)', '$select=id'),
        (GET, '/v1.0/users/bob(id=1)@contoso.com', '$select=id'),
        (GET, '/v1.0/users/a@b%28c%29', '$select=id'),
        (GET, '/v1.0/users/bob', '$select=id'),
        (GET, '/v1.0/users/0f5a7a0e-1111-2222-3333-444455556666', '$select=id'),
        # an "@" with nothing on one side of it
        (GET, '/v1.0/users/@contoso.com', '$select=id'),
        (GET, '/v1.0/users/bob@', '$select=id'),
        (GET, '/v1.0/users/%40', '$select=id'),
        # a drive by id under a listed user: Word's export writes by its folder's item id instead
        (PUT, '/v1.0/users/alice@contoso.com/drives/b!x/root:/Docs/a.pdf:/content', ''),
        # the export's form with a path below the folder, an escaped ":" or another action
        (PUT, f'{USER}/drive/items/01PARENT:/Docs/a.pdf:/content', ''),
        (PUT, f'{USER}/drive/items/01PARENT:/a%3A.pdf:/content', ''),
        (POST, f'{USER}/drive/items/01PARENT:/a.pdf:/content', ''),
        (PUT, '/v1.0/users/mallory@contoso.com/drive/items/01PARENT:/a.pdf:/content', ''),
        (GET, '/v1.0/users/bob@contoso.com', '$select=id&$expand=manager'),
        (GET, '/v1.0/users/bob@contoso.com', '$filter=x'),
        # expansion, restore, versions, the signed-in user, a batch, another API version
        (GET, f'{USER}/messages/AAMk', '$expand=attachments'),
        (POST, f'{USER}/drive/items/01AB/restore', ''),
        (GET, f'{USER}/drive/items/01AB/versions', ''),
        (GET, '/v1.0/me/drive', ''),
        (POST, '/v1.0/$batch', ''),
        (GET, '/beta/users/alice@contoso.com/drive', ''),
        # an escaped ":" ending an item path early, to reach an action
        (POST, f'{USER}/drive/root:/a%3A/invite', ''),
        # a listed user's path by a method its rule does not list
        (DELETE, f'{USER}/mailFolders/inbox', ''),
        (PUT, f'{USER}/sendMail', ''),
    ],
)
def test_microsoft_users_refuses_other_users_listings_and_calls_its_nodes_never_make(method, path, query):
    assert not _permits(THIRD_DELIVERY_RULES['microsoft_users'], method, path, ('alice@contoso.com',), query=query)


def test_microsoft_users_reaches_no_listed_users_paths_with_no_user_granted():
    rules = THIRD_DELIVERY_RULES['microsoft_users']
    assert _permits(rules, GET, f'{USER}/drive', ('alice@contoso.com',))
    assert not _permits(rules, GET, f'{USER}/drive', ())
    assert not _permits(rules, GET, f'{USER}/drive', ('bob@contoso.com',))


def test_an_alternative_outside_a_group_is_refused_as_the_engine_refuses_it():
    # the proxy took one and matched it from the path's start (R330): both parsers refuse it now
    with pytest.raises(RuleError, match='has an alternative outside a group, which is not anchored'):
        parse_rules([{'url': '^/admin|/keys'}], 'deny', allow=False)
    rules = _rules(deny=[{'url': '^(/admin|/keys)'}])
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


# ==== The shared firestore type: gRPC method paths ======================================

FIRESTORE = _shared_rules('firestore')

#: The method path of each call db_firestore makes, as the gRPC relay judges a stream's (POST, its path).
FIRESTORE_CALLS = [
    '/google.firestore.v1.Firestore/ListCollectionIds',  # collections listed
    '/google.firestore.v1.Firestore/Commit',  # documents written
    '/google.firestore.v1.Firestore/BatchGetDocuments',  # documents read by name
]


@pytest.mark.parametrize('path', FIRESTORE_CALLS)
def test_firestore_allows_each_call_db_firestore_makes(path):
    assert path_ambiguity(path) is None
    assert _permits(FIRESTORE, POST, path)


@pytest.mark.parametrize(
    'path',
    [
        # the service's other methods: queries, listeners, writes outside a commit, transactions
        '/google.firestore.v1.Firestore/RunQuery',
        '/google.firestore.v1.Firestore/RunAggregationQuery',
        '/google.firestore.v1.Firestore/PartitionQuery',
        '/google.firestore.v1.Firestore/Listen',
        '/google.firestore.v1.Firestore/Write',
        '/google.firestore.v1.Firestore/BatchWrite',
        '/google.firestore.v1.Firestore/GetDocument',
        '/google.firestore.v1.Firestore/ListDocuments',
        '/google.firestore.v1.Firestore/DeleteDocument',
        '/google.firestore.v1.Firestore/BeginTransaction',
        # a method's name whole and as written
        '/google.firestore.v1.Firestore/CommitX',
        '/google.firestore.v1.Firestore/commit',
        '/google.firestore.v1.Firestore/Commit/x',
        # another service or version; the name's "." is a dot, never "any character"
        '/google.firestore.admin.v1.FirestoreAdmin/ListDatabases',
        '/google.firestore.v1beta1.Firestore/Commit',
        '/google.datastore.v1.Datastore/Commit',
        '/googleXfirestore.v1.Firestore/Commit',
        '/x/google.firestore.v1.Firestore/Commit',
    ],
)
def test_firestore_refuses_every_other_method_path(path):
    assert not _permits(FIRESTORE, POST, path)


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


def test_qdrant_allows_exactly_get_slash_for_the_version_check():
    # The server's name and version: no collection, and nothing else at the root
    assert _permits(QDRANT, GET, '/', targets=('docs',))
    for method in (POST, PUT, DELETE, HEAD):
        assert not _permits(QDRANT, method, '/', targets=('docs',))
    for path in ('/cluster', '/telemetry', '/metrics', '/healthz', '/aliases', '//', '/%2F'):
        assert not _permits(QDRANT, GET, path, targets=('docs',))


def test_a_per_call_grant_allows_each_collection_its_connection_lists_and_no_other():
    # perCall: the grant is the connection's whole list, and each request's collection is judged against it
    listed = ('ROCKETRIDE', 'invoices')
    for collection in listed:
        assert _permits(QDRANT, POST, f'/collections/{collection}/points/query', targets=listed)
    assert not _permits(QDRANT, POST, '/collections/payroll/points/query', targets=listed)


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


# ==== Body targets ========================================================================


def _found(path, document):
    """Every value a body path finds in a document, sorted for comparison."""
    return sorted(json.dumps(value) for value in parse_body_path(path, 'path').values(document))


def _refused(path, document):
    """Whether a body path refuses a document's shape (:class:`BodyShapeError`) rather than reading it."""
    try:
        list(parse_body_path(path, 'path').values(document))
    except BodyShapeError:
        return True
    return False


def test_a_body_path_is_a_json_pointer_with_a_star_or_a_repeated_member():
    assert parse_body_path('/lookup_from/collection', 'p').segments == ('lookup_from', 'collection')
    assert parse_body_path('/prefetch*/x', 'p').segments == (Repeat('prefetch'), 'x')
    assert parse_body_path('/a/*/b', 'p').segments == ('a', ANY_MEMBER, 'b')
    # RFC 6901's two escapes, "~1" for "/" and "~0" for "~", in a repeated member's name too
    assert parse_body_path('/a~1b/c~0d/~01', 'p').segments == ('a/b', 'c~d', '~1')
    assert parse_body_path('/a~1b*/c', 'p').segments == (Repeat('a/b'), 'c')


@pytest.mark.parametrize(
    'path, match',
    [
        ('', 'JSON pointer'),
        ('lookup_from/collection', 'JSON pointer'),
        (['/x'], 'JSON pointer'),
        (7, 'JSON pointer'),
        ('/a~2b', '"~0" or "~1"'),
        ('/a~', '"~0" or "~1"'),
        # "**" is no longer read: it could not tell a server's array form of an object from data
        ('/a/**', 'uses "\\*\\*"'),
        ('/**', 'uses "\\*\\*"'),
        ('/prefetch/**/lookup_from/collection', 'as "/prefetch\\*/lookup_from/collection"'),
        # a repeated member names the levels a target is found in, never the target
        ('/a/b*', 'ends in a repeated member'),
        ('/a*', 'ends in a repeated member'),
        # as the engine refuses them: an empty segment, a "*" anywhere else, a long path
        ('/', 'empty segment'),
        ('/a//b', 'empty segment'),
        ('/a/', 'empty segment'),
        ('/*a/b', 'neither a whole segment'),
        ('/a*b/c', 'neither a whole segment'),
        ('/a**/b', 'neither a whole segment'),
        ('/a/***/b', 'neither a whole segment'),
        ('/a/*~0/b', 'neither a whole segment'),
        ('/' + 'a' * 256, 'longer than 256'),
    ],
)
def test_a_body_path_that_is_not_a_pointer_to_a_member_is_refused(path, match):
    with pytest.raises(RuleError, match=match):
        parse_body_path(path, 'path')


def test_a_star_is_every_member_of_an_object_or_element_of_an_array():
    document = {'a': {'x': {'c': 1}, 'y': {'c': 2}}, 'b': [{'c': 3}, {'c': 4}, {'d': 5}]}
    assert _found('/a/*/c', document) == ['1', '2']
    assert _found('/b/*/c', document) == ['3', '4']
    assert _found('/*/*/c', document) == ['1', '2', '3', '4']
    # One level only: "c" read in b's list, which is no object, refuses the body
    assert _refused('/*/c', document)
    # A star on text refuses; on null it finds nothing
    assert _refused('/s/*', {'s': 'text'}) and _found('/n/*', {'n': None}) == []


@pytest.mark.parametrize(
    'path, found',
    [
        ('/a/0', ['"x"']),
        ('/a/2', ['{"k": "z"}']),
        ('/a/2/k', ['"z"']),
        ('/a/3', []),  # past the end
        ('/missing/x', []),
        ('/n', ['null']),  # a JSON null at the end is a value found (and no target)
        ('/n/x', []),  # on the way, a null is nothing named there
        ('/o/0', ['"zero"']),  # an index read in an object is a member's name
    ],
)
def test_a_member_is_found_by_name_and_an_element_by_index(path, found):
    assert _found(path, {'a': ['x', 'y', {'k': 'z'}], 'n': None, 'o': {'0': 'zero'}}) == found


@pytest.mark.parametrize(
    'path',
    [
        '/a/k',  # a member's name read in an array: a server may read the array as that object
        '/a/-',  # RFC 6901's next element, which no array holds: no index
        '/a/01',  # a leading zero is no index
        '/s/x',  # text has no member
        '/t/x',  # nor has a number or a boolean
        '/f/x',
    ],
)
def test_a_member_read_in_anything_but_an_object_refuses_the_body(path):
    assert _refused(path, {'a': ['x', 'y'], 's': 'text', 't': 7, 'f': False})


@pytest.mark.parametrize(
    'document',
    [
        ['payroll'],  # the whole body as an array
        {'lookup_from': ['payroll']},  # Qdrant's array form of a lookup: its fields in order
        {'lookup_from': ['payroll', 'vector']},
        {'lookup_from': 'payroll'},
        {'lookup_from': 7},
    ],
)
def test_a_lookup_in_any_shape_but_an_object_refuses_the_body(document):
    assert _refused('/lookup_from/collection', document)


def test_a_lookup_that_is_null_or_absent_names_nothing():
    assert _found('/lookup_from/collection', {'lookup_from': None}) == []
    assert _found('/lookup_from/collection', {'limit': 3}) == []
    assert _found('/lookup_from/collection', None) == []
    assert _found('/lookup_from/collection', {'lookup_from': {'collection': 'a'}}) == ['"a"']


def test_a_repeated_member_reads_every_level_object_or_list_of_objects():
    # Qdrant's query: a prefetch is one object or a list of them, each with prefetches of its own
    document = {
        'lookup_from': {'collection': 'top'},
        'prefetch': [
            {'lookup_from': {'collection': 'one'}},
            {'prefetch': {'prefetch': [{'lookup_from': {'collection': 'deep'}}, {'prefetch': None}]}},
        ],
    }
    assert _found('/prefetch*/lookup_from/collection', document) == ['"deep"', '"one"']
    assert _found('/lookup_from/collection', document) == ['"top"']
    # One level that is one object; none at all; a level that is null
    assert _found('/prefetch*/lookup_from/collection', {'prefetch': {'lookup_from': {'collection': 'p'}}}) == ['"p"']
    assert _found('/prefetch*/lookup_from/collection', {'query': [0.1, 0.2]}) == []
    assert _found('/prefetch*/lookup_from/collection', {'prefetch': None}) == []
    assert _found('/prefetch*/lookup_from/collection', {'prefetch': []}) == []


@pytest.mark.parametrize(
    'document',
    [
        # a prefetch written as an array of its fields, at the top and inside another
        {'prefetch': [[None, [0.1, 0.2], None, None, None, None, 10, ['payroll']]]},
        {'prefetch': {'prefetch': [['payroll']]}},
        # a list of prefetches holding something that is no prefetch
        {'prefetch': [{'limit': 3}, 'payroll']},
        {'prefetch': [{'limit': 3}, None]},
        {'prefetch': 'payroll'},
        # a prefetch whose lookup is in its array form
        {'prefetch': [{'lookup_from': ['payroll']}]},
        {'prefetch': {'prefetch': {'lookup_from': ['payroll']}}},
        # the whole body as an array
        [{'prefetch': {'lookup_from': {'collection': 'payroll'}}}],
    ],
)
def test_a_prefetch_in_any_shape_but_objects_refuses_the_body(document):
    assert _refused('/prefetch*/lookup_from/collection', document)


def test_a_query_with_vectors_filters_and_ids_beside_its_lookups_reads_only_its_lookups():
    """What a query holds besides its lookups (vectors, lists of ids or values) is never read as a lookup."""
    document = {
        'query': {'recommend': {'positive': ['3f6c1a52-8c4e-4d2e-9a51-1b2c3d4e5f60', 17], 'negative': [[0.5, 0.25]]}},
        'filter': {'must': [{'key': 'tag', 'match': {'any': ['a', 'b']}}]},
        'with_payload': ['title', 'body'],
        'prefetch': [
            {'query': [0.1, 0.2, 0.3], 'using': 'dense', 'lookup_from': {'collection': 'one', 'vector': 'v'}},
            {'query': [[0.1, 0.2], [0.3, 0.4]], 'using': 'colbert', 'limit': 20},
            {'query': {'indices': [1, 7], 'values': [0.5, 0.25]}, 'using': 'sparse', 'prefetch': {'query': [0.9]}},
        ],
        'lookup_from': {'collection': 'two'},
    }
    assert _found('/prefetch*/lookup_from/collection', document) == ['"one"']
    assert _found('/lookup_from/collection', document) == ['"two"']


def test_a_path_of_256_characters_is_taken():
    assert parse_body_path('/' + 'a' * 255, 'p').segments == ('a' * 255,)


def test_a_body_nested_as_deep_as_the_parser_allows_is_walked_without_recursion():
    depth = 5000
    document = {'x': 'v'}
    for _ in range(depth):
        document = {'p': [document]}
    assert _found('/p*/x', document) == ['"v"']


def test_a_wide_body_is_walked_in_the_time_its_size_takes():
    document = {'items': [{'n': index} for index in range(200_000)]}
    started = time.perf_counter()
    assert len(list(parse_body_path('/items/*/n', 'path').values(document))) == 200_000
    assert time.perf_counter() - started < 5


def test_an_entry_matches_its_method_and_its_url_from_the_paths_start():
    entry = parse_body_target(
        {'url': '^/collections/[^/]+/points/query/?$', 'method': 'POST', 'paths': ['/lookup_from/collection']},
        'entry',
    )
    assert entry.matches('POST', '/collections/a/points/query')
    assert entry.matches('post', '/collections/a/points/query/')
    assert not entry.matches('PUT', '/collections/a/points/query')
    assert not entry.matches('POST', '/x/collections/a/points/query')
    # no method: any
    anyone = parse_body_target({'url': '^/c/[^/]+$', 'paths': ['/init_from/collection']}, 'entry')
    assert anyone.matches('PUT', '/c/a') and anyone.matches('POST', '/c/a')
    # a list of methods, as a rule takes
    listed = parse_body_target({'url': '^/c', 'method': ['PUT', 'PATCH'], 'paths': ['/a']}, 'entry')
    assert listed.matches('PATCH', '/c') and not listed.matches('POST', '/c')


def test_an_entry_lists_its_members_as_written_and_one_without_limits_none():
    entry = parse_body_target(
        {'url': '^/k$', 'method': ['POST', 'PUT'], 'paths': ['/c/name'], 'members': ['c', 'f', 'x.y', '~0']}, 'entry'
    )
    assert entry.members == frozenset({'c', 'f', 'x.y', '~0'})
    assert parse_body_target({'url': '^/k$', 'paths': ['/c/name']}, 'entry').members is None


def test_an_entry_finds_values_at_every_one_of_its_paths():
    entry = parse_body_target({'url': '^/q', 'paths': ['/a', '/b/*']}, 'entry')
    assert sorted(entry.values({'a': 1, 'b': [2, 3], 'c': 4})) == [1, 2, 3]


@pytest.mark.parametrize(
    'raw, match',
    [
        ('x', 'is an object'),
        ({'url': '^/q', 'paths': ['/a'], 'header': {}}, 'holds header'),
        ({'paths': ['/a']}, 'regular expression'),
        ({'url': '/q', 'paths': ['/a']}, 'anchored'),
        ({'url': '^/(a)\\1', 'paths': ['/a']}, 'uses a backreference'),
        ({'url': '^/(a{1000}){1000}', 'paths': ['/a']}, 'linear time'),
        ({'url': '^/c/($scopes)', 'paths': ['/a']}, 'only in a rule'),
        ({'url': '^/q', 'method': 'post', 'paths': ['/a']}, 'method'),
        ({'url': '^/q', 'method': [], 'paths': ['/a']}, 'method'),
        ({'url': '^/q'}, 'paths list'),
        ({'url': '^/q', 'paths': []}, 'paths list'),
        ({'url': '^/q', 'paths': '/a'}, 'paths list'),
        ({'url': '^/q', 'paths': ['a']}, 'JSON pointer'),
        ({'url': '^/q', 'paths': ['/a/**']}, 'uses "\\*\\*"'),
        ({'url': '^/q', 'paths': [f'/p{index}' for index in range(17)]}, 'more than 16'),
        # members: 1 to 32 names as written, once each, on an entry for a JSON body
        ({'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': []}, '1 to 32 top-level member names'),
        ({'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': 'a'}, '1 to 32 top-level member names'),
        (
            {'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': [f'm{i}' for i in range(33)]},
            '1 to 32 top-level member names',
        ),
        ({'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': ['a', '']}, 'not text, or an empty one'),
        ({'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': ['a', 1]}, 'not text, or an empty one'),
        ({'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': ['find*']}, 'never a pattern'),
        ({'url': '^/q', 'method': 'POST', 'paths': ['/a'], 'members': ['a', 'b', 'a']}, 'name "a" twice'),
        ({'url': '^/q', 'paths': ['/a'], 'members': ['a']}, 'JSON body only'),
        ({'url': '^/q', 'method': 'GET', 'paths': ['/a'], 'members': ['a']}, 'JSON body only'),
        ({'url': '^/q', 'method': ['POST', 'DELETE'], 'paths': ['/a'], 'members': ['a']}, 'JSON body only'),
    ],
)
def test_an_entry_the_proxy_cannot_apply_is_refused(raw, match):
    with pytest.raises(RuleError, match=match):
        parse_body_target(raw, 'entry')


@pytest.mark.parametrize('raw', [[], {}, 'x', None])
def test_body_targets_are_a_list_of_entries(raw):
    with pytest.raises(RuleError, match='list of entries'):
        parse_body_targets(raw, 'bodyTargets')


def test_body_targets_hold_32_entries_at_most_and_an_entry_16_paths():
    entry = {'url': '^/q', 'paths': [f'/p{index}' for index in range(16)]}
    assert len(parse_body_targets([entry] * 32, 'bodyTargets')) == 32
    with pytest.raises(RuleError, match='more than 32'):
        parse_body_targets([entry] * 33, 'bodyTargets')


# ==== Scope patterns (O8, O10): a connection's bucket as a pattern ====================

#: Patterns, the names each names and those it does not (decoded, as the object path reads a bucket).
SCOPE_PATTERNS = [
    ('logs-*', ['logs-a', 'logs-', 'logs-2026.01'], ['log', 'xlogs-a', 'logsa']),
    ('*', ['a', '$web', 'my-bucket'], []),
    ('[ab]*', ['a', 'bx'], ['c', 'xa']),
    ('[!x]?', ['ab', '$w'], ['xb', 'a', 'abc']),
    ('a[0-9]b', ['a5b'], ['aab', 'a55b']),
    ('[a-c-]x', ['bx', '-x'], ['dx']),
    ('$web', ['$web'], ['web', 'xweb']),
    ('logs-??', ['logs-ab'], ['logs-a', 'logs-abc']),
]

#: Targets written as patterns that are not, and why (the save refuses each with it).
BROKEN_PATTERNS = [
    ('[ab', 'a "[" opens a class it never closes'),
    ('a]', 'a "]" closes no class'),
    ('[]', 'a class lists nothing'),
    ('[!]', 'a class lists nothing'),
    ('[z-a]', 'a range runs backwards'),
    ('[a-9]', 'a range runs between two letters of one case or two digits only'),
    ('[a b]', 'a class lists a character no name holds (letters, digits, "-", ".", "_" or "$")'),
    ('a[[b]', 'a class holds a "["'),
]


@pytest.mark.parametrize('pattern, names, others', SCOPE_PATTERNS)
def test_a_pattern_names_the_buckets_it_matches_and_no_other(pattern, names, others):
    assert scope_pattern_problem(pattern) is None
    for name in names:
        assert pattern_matches(pattern, name), name
    for name in others:
        assert not pattern_matches(pattern, name), name


@pytest.mark.parametrize('pattern, names, others', SCOPE_PATTERNS)
def test_a_patterns_path_form_matches_the_same_names_as_a_client_sends_them(pattern, names, others):
    # In $scopes: a name as it is and as a client escapes it ($web as %24web), never another
    expression = scope_pattern_regex(pattern)
    for name in names:
        for form in {name, name.replace('$', '%24')}:
            assert re2.fullmatch(expression, form), form
    for name in others:
        assert not re2.fullmatch(expression, name), name


def test_a_patterns_path_form_never_reaches_past_its_segment_or_an_empty_one():
    # "*" is one or more of a name's characters: never "", "/", or an escape other than %24
    for pattern in ('*', 'a*', '?', '[!x]'):
        expression = scope_pattern_regex(pattern)
        for segment in ('', 'a/b', 'a%2Fb', 'a%2fb', 'a%25', 'a%5Cb', '%00', '%78'):
            assert not re2.fullmatch(expression, segment), (pattern, segment)
    assert re2.fullmatch(scope_pattern_regex('*'), '%24web')


def test_a_pattern_of_many_stars_is_matched_in_re2_and_names_nothing_it_does_not_spell():
    # A backtracking engine tries each way to divide the name among the stars before it says no,
    # holding the proxy's loop; RE2's time is linear in the name's length
    pattern = '*a*a*a*a*a*a*a*a*a*a*b'
    assert scope_pattern_problem(pattern) is None
    assert not isinstance(rules_module._name_regex(pattern), re.Pattern)
    assert not pattern_matches(pattern, 'a' * 40)
    assert pattern_matches(pattern, 'a' * 40 + 'b')


@pytest.mark.parametrize('pattern, reason', BROKEN_PATTERNS)
def test_a_target_written_as_a_pattern_that_is_not_one_is_named_and_matches_nothing(pattern, reason):
    assert scope_pattern_problem(pattern) == reason
    assert scope_pattern_regex(pattern) is None and not pattern_matches(pattern, 'a')


def test_a_list_admits_a_name_by_itself_or_by_a_pattern_and_a_nodes_pattern_by_itself_or_star():
    assert scopes_admit(['logs-*'], 'logs-a', patterns=True)
    assert not scopes_admit(['logs-*'], 'log', patterns=True)
    # a node's own pattern (a converted pipe's path): the same pattern, or "*", never one judged to lie within
    assert scopes_admit(['logs-*'], 'logs-*', patterns=True)
    assert scopes_admit(['*'], 'logs-*', patterns=True)
    assert not scopes_admit(['logs-*'], 'logs-b*', patterns=True)
    # a type that takes no patterns: every target a name, "logs-*" only itself
    assert not scopes_admit(['logs-*'], 'logs-a', patterns=False)
    assert scopes_admit(['logs-*'], 'logs-*', patterns=False)
    # a pattern stored broken admits nothing but itself
    assert not scopes_admit(['[ab'], 'a', patterns=True)


def test_scopes_stand_for_a_patterns_names_only_on_a_type_that_takes_patterns():
    assert scopes_alternation(['a*'], patterns=False) == '(?:a\\*|a\\%2A)'
    on = scopes_alternation(['a*', 'b'], patterns=True)
    assert re2.fullmatch(on, 'abc') and re2.fullmatch(on, 'b') and not re2.fullmatch(on, 'c')
    # a broken pattern stands for nothing; with nothing else, $scopes matches nothing
    assert scopes_alternation(['[ab'], patterns=True) is None


# a name, its escapes as a client writes them, a pattern and the segments it names
@pytest.mark.parametrize(
    'targets, patterns, segments',
    [
        (['my docs'], False, ['my docs', 'my%20docs']),
        (['$root'], False, ['$root', '%24root']),
        (['logs-*', '[ab]?'], True, ['logs-2026', 'logs-%24', 'ax', 'b%24']),
        (['*'], True, ['anything-at-all']),
    ],
)
def test_any_targets_matches_every_segment_some_targets_scopes_match_and_no_slash(targets, patterns, segments):
    # A frame type's handshake reads $scopes as ANY_TARGETS (Status's review of PR 4, R-g): sound only if
    # it is never narrower than what a grant's targets make of it
    alternation = scopes_alternation(targets, patterns=patterns)
    for segment in segments:
        assert re2.fullmatch(alternation, segment), segment
        assert re2.fullmatch(ANY_TARGETS, segment), segment
    assert not re2.fullmatch(ANY_TARGETS, 'a/b')


def test_a_bucket_a_pattern_names_is_reached_and_one_it_does_not_is_named():
    s3 = _shipped('s3')
    assert s3.scope_patterns
    check_request(s3, ('logs-*',), GET, '/logs-2026/k', _headers())
    with pytest.raises(Refused) as refused:
        check_request(s3, ('logs-*',), GET, '/log/k', _headers(), whole_list=True)
    assert 'connection does not list "log"' in str(refused.value)
    # an escaped "/" in the bucket's segment is refused before any pattern is read
    with pytest.raises(Refused):
        check_request(s3, ('*',), GET, '/a%2Fb/k', _headers())


def test_azure_containers_by_pattern_include_the_ones_sent_escaped():
    azure = _shipped('azure_blob')
    check_request(azure, ('*',), GET, '/%24web/index.html', _headers())
    check_request(azure, ('$*',), GET, '/$logs/a', _headers())


def test_a_pattern_on_a_type_that_takes_none_is_the_name_it_spells():
    # qdrant takes no patterns: a collection "logs-*" grants that name, never "logs-a"
    qdrant = _shipped('qdrant')
    assert not qdrant.scope_patterns
    with pytest.raises(Refused):
        check_request(qdrant, ('logs-*',), GET, '/collections/logs-a', _headers())


# ==== MCP servers (tool_mcp_client's connection mode, and Butterbase's) ==================

#: The headers each MCP call carries as the node sends it: a JSON-RPC POST, the legacy stream's GET, a session's end.
MCP_POST = {'content_type': 'application/json'}
MCP_GET = {'accept': 'text/event-stream'}
MCP_DELETE = {'mcp_session_id': 'a1b2c3'}

#: Each MCP type's node calls (method, path, query, headers), every one allowed, and close neighbours its rules
#: refuse. The mcp type's path is the user's endpoint (and the message path its server names), so every path
#: is taken; each call is held to its method, the header the node always sends with it, and a POST's query
#: to the session's id.
MCP_TYPES = {
    'mcp': (
        [
            (POST, '/mcp', '', MCP_POST),
            (POST, '/v1/tools/mcp', '', MCP_POST),
            (POST, '/messages/', 'session_id=abc', MCP_POST),
            (POST, '/message', 'sessionId=abc', MCP_POST),
            (GET, '/sse', '', MCP_GET),
            (DELETE, '/mcp', '', MCP_DELETE),
        ],
        [
            # a POST that is no JSON-RPC message, or names a query other than the session's id
            (POST, '/mcp', '', {}),
            (POST, '/upload', '', {'content_type': 'multipart/form-data'}),
            (POST, '/messages/', 'session_id=abc&key=x', MCP_POST),
            (POST, '/mcp', 'api_key=x', MCP_POST),
            # a GET that asks for no event stream (a plain resource read with the token)
            (GET, '/admin', '', {}),
            (GET, '/admin', '', {'accept': 'application/json'}),
            # a DELETE naming no session, and the methods the node never sends
            (DELETE, '/mcp', '', {}),
            (PUT, '/mcp', '', MCP_POST),
            (PATCH, '/mcp', '', MCP_POST),
        ],
    ),
    'butterbase': (
        [
            (POST, '/mcp', '', MCP_POST),
            (DELETE, '/mcp', '', MCP_DELETE),
        ],
        [
            (GET, '/mcp', '', MCP_GET),
            (POST, '/mcp/', '', MCP_POST),
            (POST, '/v1/app_1/rows', '', MCP_POST),
            (POST, '/mcp', '', {}),
            (POST, '/mcp', 'x=1', MCP_POST),
            (DELETE, '/mcp', '', {}),
        ],
    ),
}

#: Each type's rules, read from the file the engine parses.
MCP_RULES = {name: _shared_rules(name) for name in MCP_TYPES}


@pytest.mark.parametrize(
    'name, method, path, query, headers',
    [(name, *call) for name, (allowed, _) in MCP_TYPES.items() for call in allowed],
)
def test_an_mcp_type_allows_each_call_its_node_makes(name, method, path, query, headers):
    assert path_ambiguity(path) is None
    assert _permits(MCP_RULES[name], method, path, headers=_headers(**headers), query=query)


@pytest.mark.parametrize(
    'name, method, path, query, headers',
    [(name, *call) for name, (_, refused) in MCP_TYPES.items() for call in refused],
)
def test_an_mcp_type_refuses_a_call_its_node_never_makes(name, method, path, query, headers):
    assert not _permits(MCP_RULES[name], method, path, headers=_headers(**headers), query=query)


def test_the_mcp_type_takes_every_path_so_only_the_ambiguity_check_stands_before_a_traversal():
    # Pinned: "^/.*$" admits any endpoint path a user names, these among them
    assert _permits(MCP_RULES['mcp'], POST, '/mcp/../admin', headers=_headers(**MCP_POST))
    with pytest.raises(Refused) as refused:
        check_request(_shipped('mcp'), (), POST, '/mcp/../admin', _headers(**MCP_POST))
    assert refused.value.code == 'request_not_allowed'
