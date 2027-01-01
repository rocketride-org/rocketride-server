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


"""Unit tests for ai.credentials.origins: the key guard a keyring checks inside its write."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ai.credentials.credential_types import parse_type, sending_fields
from ai.credentials.keyring import AccountRef
from ai.credentials.origins import KeyElsewhere, KeyGuard, KeyNotCarried, effective_fields

from .types_fixture import field, mode_field, moded

#: A type with a URL, a region, a multi-line CA and a key.
ACME = parse_type(
    'acme',
    {
        'label': 'Acme',
        'properties': [
            field('url'),
            {**field('region'), 'default': 'eu'},
            {**field('ca'), 'format': 'textarea'},
            field('apikey'),
        ],
    },
)


def _row(**fields):
    """A keyring row of the type holding those fields."""
    return AccountRef('row-1', 'user', 'acme', 'work', '', fields, {})


def _guard(stored=None, **extra):
    """The guard of an update writing ``stored`` (no fields written when None)."""
    names = tuple(name for name in ACME.fields if name in sending_fields(ACME))
    defaults = (('region', 'eu'),)
    if stored is None:
        return KeyGuard(ACME, names, defaults, (), writes_fields=False, **extra)
    return KeyGuard(ACME, names, defaults, tuple((name, stored.get(name)) for name in names), **extra)


HELD = {'url': 'https://a.example', 'region': 'us', 'ca': ''}


def test_the_guards_sending_fields_are_the_non_secret_ones():
    assert _guard().sending == ('url', 'region', 'ca')


@pytest.mark.parametrize('name, value', [('url', 'https://b.example'), ('region', 'ap'), ('ca', 'PEM')])
def test_a_change_of_any_non_secret_field_without_the_key_is_refused(name, value):
    guard = _guard({**HELD, name: value})
    assert guard.moved(_row(**HELD)) == (name,)
    with pytest.raises(KeyNotCarried) as refused:
        guard.check(_row(**HELD), holds_key=True)
    assert refused.value.moved == (name,) and refused.value.field == f'fields.{name}'
    assert 'needs the key entered again' in str(refused.value)


def test_a_value_differing_only_in_the_whitespace_a_save_trims_moves_nothing():
    guard = _guard({**HELD, 'url': ' https://a.example\n', 'region': '\tus '})
    assert guard.moved(_row(**HELD)) == ()
    guard.check(_row(**HELD), holds_key=True)


def test_a_field_kept_exactly_is_compared_exactly():
    row = _row(**{**HELD, 'ca': 'PEM\n'})
    assert _guard({**HELD, 'ca': 'PEM'}).moved(row) == ('ca',)


def test_a_blank_value_reads_as_the_declared_default():
    row = _row(url='https://a.example', ca='')
    assert _guard({'url': 'https://a.example', 'region': 'eu', 'ca': None}).moved(row) == ()
    assert _guard({'url': 'https://a.example', 'region': 'us'}).moved(row) == ('region',)


def test_a_change_carrying_the_key_or_on_a_row_holding_none_is_allowed():
    moving = _guard({**HELD, 'url': 'https://b.example'})
    moving.check(_row(**HELD), holds_key=False)
    replace(moving, carries_key=True).check(_row(**HELD), holds_key=True)


def test_an_update_writing_no_fields_moves_nothing():
    assert _guard().moved(_row(**HELD)) == ()
    _guard().check(_row(**HELD), holds_key=True)


def test_a_stated_destination_must_be_where_the_row_sends_its_key_after_the_update():
    row = _row(**HELD)
    stated = (('url', 'https://a.example'), ('region', 'us'), ('ca', ''))
    _guard(carries_key=True, stated=stated).check(row, holds_key=True)
    elsewhere = _guard(carries_key=True, stated=(('url', 'https://evil.example'), ('region', 'us')))
    with pytest.raises(KeyElsewhere) as refused:
        elsewhere.check(row, holds_key=True)
    assert refused.value.differing == ('url',) and refused.value.field == 'destination.url'
    # A stated value is compared trimmed, as the fields are
    _guard(carries_key=True, stated=(('url', ' https://a.example '), ('region', 'us'))).check(row, holds_key=True)


def _legacy(**fields):
    """A row saved before its type had a URL field: the address it was made for is its saved origin."""
    return AccountRef('row-1', 'user', 'acme', 'work', 'https://saved.example', fields, {})


def test_a_row_with_no_url_reads_its_saved_origin_as_its_url_and_a_url_it_holds_wins():
    assert effective_fields(ACME, _legacy())['url'] == 'https://saved.example'
    assert effective_fields(ACME, _legacy(url='  '))['url'] == 'https://saved.example'
    assert effective_fields(ACME, _legacy(url='https://own.example'))['url'] == 'https://own.example'
    # A type with no URL field reads the fields as they are; None is no type
    keyed = parse_type('keyed', {'label': 'Keyed', 'properties': [field('apikey')]})
    assert 'url' not in effective_fields(keyed, _legacy()) and 'url' not in effective_fields(None, _legacy())
    # The row is not changed
    row = _legacy()
    effective_fields(ACME, row)
    assert row.fields == {}


def test_a_key_rotation_on_a_legacy_row_is_compared_with_the_url_the_node_is_handed():
    # The node is handed the saved origin as its URL: a rotation stating that URL goes through, and the
    # receipt names it; one stating another URL, or none, is refused, as for any row
    row = _legacy(region='us')
    _guard(carries_key=True, stated=(('url', 'https://saved.example'), ('region', 'us'))).check(row, holds_key=True)
    assert _guard().values(row)['url'] == 'https://saved.example'
    for stated in ((('url', 'https://other.example'), ('region', 'us')), (('region', 'us'),)):
        with pytest.raises(KeyElsewhere) as refused:
            _guard(carries_key=True, stated=stated).check(row, holds_key=True)
        assert refused.value.differing == ('url',)


def test_values_answer_where_a_rows_key_goes_its_defaults_filled_and_blanks_left_out():
    assert _guard().values(_row(url='https://a.example', ca='')) == {'url': 'https://a.example', 'region': 'eu'}


def test_a_stored_field_the_type_no_longer_declares_is_served_as_stored():
    """A row keeps a field its type has since dropped (an S3 row's retired verifyCertificate): nothing deletes it,
    and it is served as stored, so the engine is what ignores it.
    """
    s3 = parse_type('s3', {'label': 'S3', 'properties': [field('endpoint'), field('secretAccessKey')]})
    row = AccountRef(
        'row-1', 'user', 's3', 'work', '', {'endpoint': 'https://minio.example', 'verifyCertificate': False}, {}
    )
    assert effective_fields(s3, row) == {'endpoint': 'https://minio.example', 'verifyCertificate': False}


def _cloud():
    """A type whose two credential modes each hold a region with a default, beside a key every mode shares."""
    return parse_type(
        'cloud',
        moded(
            [field('apikey')],
            {
                'gcp': [mode_field('gcp', 'region', default='us-central1')],
                'azure': [mode_field('azure', 'region', default='eastus2')],
            },
            default='gcp',
        ),
    )


def _rotation(ctype, stated):
    """The guard of a key-only rotation (no fields written) stating where its key goes."""
    names = tuple(name for name in ctype.fields if name in sending_fields(ctype))
    defaults = (('gcp.region', 'us-central1'), ('azure.region', 'eastus2'))
    return KeyGuard(ctype, names, defaults, (), writes_fields=False, carries_key=True, stated=stated)


def test_a_destination_stated_for_another_mode_than_the_row_is_in_differs():
    """
    A key confirmed for the mode the row was in before another write changed it goes nowhere it was confirmed for.

    The row is in ``azure`` at its default region now. A rotation stating the ``gcp`` region names no field of the
    row's mode, and the ``azure`` region it leaves out reads as its default, the same as the row's: without the
    other-mode rule nothing would differ and the key would be saved.
    """
    ctype = _cloud()
    row = AccountRef('row-1', 'user', 'cloud', 'work', '', {'credentialMode': 'azure'}, {})

    with pytest.raises(KeyElsewhere) as refused:
        _rotation(ctype, (('gcp.region', 'us-central1'),)).check(row, holds_key=True)
    assert refused.value.differing == ('gcp.region',)

    # The row's own mode's place, stated or left to its default, and another mode's field stated blank, differ not
    _rotation(ctype, (('azure.region', 'eastus2'),)).check(row, holds_key=True)
    _rotation(ctype, (('gcp.region', ''), ('azure.region', 'eastus2'))).check(row, holds_key=True)
