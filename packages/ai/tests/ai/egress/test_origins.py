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

"""Unit tests for ai.egress.origins: a keyring row's own origin, saved before credential types, read as its type reads origins now (R198)."""

from __future__ import annotations

import logging

import pytest

from ai.egress import origins as origins_module
from ai.egress.credential_types import parse_type
from ai.egress.keyring import AccountRef
from ai.egress.origins import effective_fields, origin_problem

from .types_fixture import bearer, regional, templated

#: A type whose origin is its connection's url field, and one whose origin is fixed.
FIELD = parse_type('lan', bearer())
FIXED = parse_type('openai', {**bearer(origin='https://api.openai.com'), 'label': 'OpenAI'})


def _row(origin='', **fields):
    """A keyring row saved with that origin of its own and those fields."""
    return AccountRef('row-1', 'user', 'lan', 'work', origin, fields, ())


# ==== effective_fields ==================================================================


@pytest.mark.parametrize('held', [None, '', '  '], ids=['missing', 'empty', 'blank'])
def test_an_empty_origin_field_takes_the_origin_the_row_was_saved_with(held):
    row = _row(' https://q.example.com:6333 ', **({} if held is None else {'url': held}), region='eu')
    assert effective_fields(row, FIELD) == {'region': 'eu', 'url': 'https://q.example.com:6333'}
    # The row's own fields are never changed
    assert row.fields.get('url') == held


@pytest.mark.parametrize('held', ['https://new.example', 0], ids=['text', 'a-number'])
def test_a_value_in_the_origin_field_wins_and_the_saved_origin_is_ignored(held):
    row = _row('https://old.example', url=held)
    assert effective_fields(row, FIELD) is row.fields


def test_a_row_saved_with_no_origin_and_a_fixed_origin_type_are_read_as_they_are():
    empty = _row('', region='eu')
    assert effective_fields(empty, FIELD) is empty.fields
    saved = _row('https://x.example', region='eu')
    assert effective_fields(saved, FIXED) is saved.fields


# ==== origin_problem ====================================================================


@pytest.mark.parametrize(
    'saved',
    ['', '   ', 'https://api.openai.com', 'https://api.openai.com/', 'HTTPS://API.OPENAI.COM:443/v1?x=1'],
)
def test_a_row_saved_with_none_or_its_types_own_origin_has_no_problem(saved):
    assert origin_problem(_row(saved), FIXED) is None


@pytest.mark.parametrize(
    'saved',
    [
        'https://x.example',
        'http://api.openai.com',  # another scheme
        'https://api.openai.com:8443',  # another port
        'https://api.openai.com:0',  # port 0 is a port, never the default
        'https://api.openai.com.evil.example',
        'api.openai.com',  # no scheme: no address the type's can be
        'https://[::1',  # not a URL at all
    ],
)
def test_a_row_saved_with_another_address_than_its_types_fixed_origin_has_a_problem_naming_the_type(saved):
    problem = origin_problem(_row(saved), FIXED)
    assert problem == (
        'This connection was saved with its own address, which OpenAI connections no longer take: create it again'
    )
    assert saved not in problem


def test_a_type_whose_origin_is_a_field_has_no_problem_whatever_the_row_was_saved_with():
    assert origin_problem(_row('https://anything.example'), FIELD) is None


# ==== Regions (R269) ======================================================================

#: A type with regions: two on one site (a base path inside the other's), two more on another, one alone,
#: and two at the root of one more site (equally good for any of its paths).
REGIONAL = parse_type(
    'qf',
    {
        **regional(
            [
                {'id': 'china', 'label': 'China', 'origin': 'https://cn.example.com/v2'},
                {'id': 'global', 'label': 'Global', 'origin': 'https://api.example.com/v1'},
                {'id': 'beta', 'label': 'Beta', 'origin': 'https://api.example.com/v1/beta'},
                {'id': 'east', 'label': 'East', 'origin': 'https://old.example.com/east'},
                {'id': 'west', 'label': 'West', 'origin': 'https://old.example.com/west'},
                {'id': 'twin-a', 'label': 'Twin A', 'origin': 'https://twin.example.com'},
                {'id': 'twin-b', 'label': 'Twin B', 'origin': 'https://twin.example.com/'},
            ]
        ),
        'label': 'Qianfan',
    },
)


def _saved(origin, **fields):
    """A row of the type with regions, saved with that origin of its own and those fields."""
    return AccountRef('row-qf', 'user', 'qf', 'work', origin, fields, ())


@pytest.mark.parametrize(
    'saved, region',
    [
        # one region on the site: that one, whatever the path
        ('https://cn.example.com', 'china'),
        ('https://cn.example.com/v2/', 'china'),
        ('HTTPS://CN.example.com:443/other', 'china'),
        # two on the site: the longest base path that prefixes the saved one, by whole segments
        ('https://api.example.com/v1', 'global'),
        ('https://api.example.com/v1/', 'global'),
        ('https://api.example.com/v1/chat', 'global'),
        ('https://api.example.com/v1/beta', 'beta'),
        ('https://api.example.com/v1/beta/chat', 'beta'),
        ('https://api.example.com/v1/betamax', 'global'),
    ],
)
def test_a_row_saved_before_its_type_had_regions_takes_the_region_its_origin_matches(saved, region):
    row = _saved(saved, note='x')
    assert effective_fields(row, REGIONAL) == {'note': 'x', 'region': region}
    assert origin_problem(row, REGIONAL) is None
    # The row's own fields are never changed
    assert 'region' not in row.fields


@pytest.mark.parametrize('saved', ['https://twin.example.com', 'https://twin.example.com/v1/chat'])
def test_two_regions_equally_good_take_the_first_of_them_on_the_saved_site_logged_once_per_row(
    saved, caplog, monkeypatch
):
    # Never the type's default (china), which is on another site
    monkeypatch.setattr(origins_module, '_AMBIGUOUS', set())
    row = _saved(saved)
    with caplog.at_level(logging.WARNING, logger='ai.egress.origins'):
        for _ in range(3):
            assert effective_fields(row, REGIONAL) == {'region': 'twin-a'}
            assert origin_problem(row, REGIONAL) is None
    (logged,) = [record for record in caplog.records if record.name == 'ai.egress.origins']
    assert 'row-qf' in logged.getMessage() and 'twin-a' in logged.getMessage()
    assert saved not in logged.getMessage()
    # Another row of the type is said again, once
    other = AccountRef('row-qf-2', 'user', 'qf', 'work', saved, {}, ())
    with caplog.at_level(logging.WARNING, logger='ai.egress.origins'):
        effective_fields(other, REGIONAL)
        effective_fields(other, REGIONAL)
    assert len([record for record in caplog.records if record.name == 'ai.egress.origins']) == 2


@pytest.mark.parametrize(
    'saved',
    [
        'https://elsewhere.example.com/v2',
        # several regions on the site, and none of their base paths prefixes the saved path:
        # none of them, and never the default on another site (cn.example.com)
        'https://old.example.com',
        'https://old.example.com/north/x',
        'https://api.example.com',
        'http://cn.example.com/v2',  # another scheme
        'https://cn.example.com:8443/v2',  # another port
        'cn.example.com',  # no URL
    ],
)
def test_a_saved_origin_matching_no_region_is_a_problem_and_fills_nothing(saved):
    row = _saved(saved)
    assert effective_fields(row, REGIONAL) == row.fields
    assert origin_problem(row, REGIONAL) == (
        'This connection was saved with its own address, which Qianfan connections no longer take: create it again'
    )


def test_a_region_in_the_field_wins_and_a_row_with_no_saved_origin_takes_the_default():
    chosen = _saved('https://elsewhere.example.com', region='global')
    assert effective_fields(chosen, REGIONAL) == chosen.fields and origin_problem(chosen, REGIONAL) is None
    for blank in ('', '  ', None):
        empty = _saved('', **({} if blank is None else {'region': blank}))
        assert effective_fields(empty, REGIONAL) == empty.fields and origin_problem(empty, REGIONAL) is None


# ==== Host templates (R269) ===============================================================

#: A type whose host is a field before pipedrive.com, one label; and one of up to three labels.
ONE_LABEL = parse_type('pd', {**templated('https://$company.pipedrive.com'), 'label': 'Pipedrive'})
THREE_LABELS = parse_type('gm', templated('https://$company.gmi-serving.com', hostLabels=3))


def _company(origin, **fields):
    """A row of the host template type, saved with that origin of its own and those fields."""
    return AccountRef('row-pd', 'user', 'pd', 'work', origin, fields, ())


@pytest.mark.parametrize(
    'saved, labels',
    [
        ('https://api.pipedrive.com', 'api'),
        ('https://api.pipedrive.com/v1', 'api'),
        ('https://ACME.Pipedrive.com:443/', 'acme'),
        ('https://acme.pipedrive.com.', 'acme'),
    ],
)
def test_a_row_saved_on_the_templates_suffix_takes_its_labels_into_the_field(saved, labels):
    for blank in ({}, {'company': ''}, {'company': '  '}):
        row = _company(saved, **blank)
        assert effective_fields(row, ONE_LABEL) == {'company': labels}
        assert origin_problem(row, ONE_LABEL) is None
    assert effective_fields(_company('https://a.b.gmi-serving.com'), THREE_LABELS) == {'company': 'a.b'}


@pytest.mark.parametrize(
    'saved',
    [
        'https://a.b.pipedrive.com',  # two labels where the type takes one
        'https://acme.example.com',
        'https://pipedrive.com',
        'https://evilpipedrive.com',
        'http://acme.pipedrive.com',
        'https://acme.pipedrive.com:8443',
        'https://acme_x.pipedrive.com',
    ],
)
def test_a_row_saved_anywhere_else_is_a_problem_and_fills_nothing(saved):
    row = _company(saved)
    assert effective_fields(row, ONE_LABEL) == row.fields
    assert origin_problem(row, ONE_LABEL) == (
        'This connection was saved with its own address, which Pipedrive connections no longer take: create it again'
    )


def test_a_value_in_the_template_field_wins_and_a_row_with_no_saved_origin_takes_the_default():
    held = _company('https://elsewhere.example.com', company='acme')
    assert effective_fields(held, ONE_LABEL) == held.fields and origin_problem(held, ONE_LABEL) is None
    # Saved under the old fixed origin with no address of its own: nothing to fill; the field's default (api) is read
    plain = _company('')
    assert effective_fields(plain, ONE_LABEL) == plain.fields and origin_problem(plain, ONE_LABEL) is None
