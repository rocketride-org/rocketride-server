# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The app entries of the sign-in payload keep every field the server puts on them.

``AccountInfo.apps`` is validated against the SDK's ``AppManifestEntry``
TypedDict, and pydantic drops a key the TypedDict does not declare: when the
model is built, and again when ``model_dump`` serializes a list assigned after
it was built (the desktop's agent tiles are appended that way). These tests
build the entries the way the server does (an app as ``resolve_app_pins``
shapes it, an agent tile from ``pipe_catalog_entry`` itself) and check that
both serializations, the connect result and the pushed account update, carry
each of them whole.
"""

from ai.account.models import AccountInfo
from ai.account.pipe_deploy import pipe_catalog_entry
from rocketride.types.client import AppManifestEntry


# =============================================================================
# ENTRIES AS THE SERVER SHAPES THEM
# =============================================================================


def _app_entry() -> dict:
    """
    One published app as ``resolve_app_pins`` shapes it, every optional key present.

    Returns:
        The entry, with a paid ``mode``, a shell filter, required permissions,
        the answering rung, a readme URL and a settings contribution.
    """
    return {
        'id': 'acme.reports',
        'moduleId': 'acme_reports',
        'name': 'Reports',
        'publisher': 'acme',
        'publisherName': 'Acme Inc',
        'description': 'Monthly reports',
        'categories': ['analytics'],
        'version': '1.4.0',
        'registryVersion': 7,
        'mode': 'subscription',
        'shells': ['saas', 'vscode'],
        'authenticated': True,
        'requiredPermissions': ['sys.view'],
        'rung': 'team',
        'teamId': 'team-1',
        'public': False,
        'appStatus': 'unsubscribed',
        'onDesktop': True,
        'icon': '/apps/acme.reports/v7/icon.svg',
        'readme': '/apps/acme.reports/v7/README.md',
        'configuration': {'title': 'Reports', 'properties': {'acme.reports.limit': {'type': 'number'}}},
        'uses': [_USE],
    }


#: What a version records it uses: one node of one of its pipes, naming its connection.
_USE = {
    'node': 'llm_1',
    'title': 'Writer',
    'provider': 'rocketride.llm_anthropic',
    'type': 'anthropic',
    'label': 'Anthropic',
    'name': 'Anthropic',
    'settings': {'model': 'claude-haiku-4-5'},
    'platformNode': True,
    'pipe': 'pipelines/report.pipe',
}


def _agent_tile() -> dict:
    """
    One desktop agent tile, built by the server's own ``pipe_catalog_entry``.

    Returns:
        The tile of a listed pipe version answering on the public rung,
        flagged on the desktop as ``desktop_pipe_tiles`` flags it.
    """
    # Step 1: a registry entry whose manifest was shaped from a full store
    # block, so every key the catalog row can carry is present
    registry_entry = {
        'version': 3,
        'metadata': {
            'manifest': {
                'name': 'Doc Brain',
                'description': 'Answers questions about documents',
                'defaultSource': 'chat',
                'tagline': 'Ask your documents',
                'categories': ['pipeline'],
                'tags': ['rag', 'docs'],
                'icon': 'icon.svg',
                'readme': 'README.md',
                'links': {'Homepage': 'https://example.com'},
                'mode': 'paywall',
                'version': '2.1.0',
            },
            'uses': [{key: value for key, value in _USE.items() if key != 'pipe'}],
        },
    }

    # Step 2: the tile as the desktop shows it: the server's builder, then
    # the desktop flag desktop_pipe_tiles sets on each tile
    tile = pipe_catalog_entry('acme.docBrain', registry_entry, 'public')
    assert tile is not None
    tile['onDesktop'] = True
    return tile


# =============================================================================
# TESTS
# =============================================================================


def test_every_key_the_server_sends_is_declared_on_the_entry_type():
    """Each key of a server-shaped app entry and agent tile is a key ``AppManifestEntry`` declares."""
    # A key missing from the TypedDict is exactly a key pydantic drops, so
    # this names the offending key instead of only failing the round trip
    declared = set(AppManifestEntry.__annotations__)
    for entry in (_app_entry(), _agent_tile()):
        assert set(entry) - declared == set()


def test_entries_built_into_the_model_keep_every_field_in_both_payloads():
    """Entries passed to ``AccountInfo(apps=...)`` reach the connect result and the push unchanged."""
    # Step 1: the model built with the entries, as every account provider builds it
    app, tile = _app_entry(), _agent_tile()
    info = AccountInfo(userId='u1', auth='rr_k', userToken='rr_k', apps=[app, tile])

    # Step 2: the connect/auth response and the pushed update each carry both entries whole
    assert info.to_connect_result()['apps'] == [app, tile]
    assert info.to_push_result()['apps'] == [app, tile]


def test_entries_assigned_after_the_model_is_built_keep_every_field_in_the_push():
    """A list assigned to ``info.apps`` (the agent tiles, the OSS manifest push) serializes whole."""
    # Step 1: the model first, then the list, as authenticate() appends the
    # desktop's tiles and manifest_push replaces the list before it pushes
    app, tile = _app_entry(), _agent_tile()
    info = AccountInfo(userId='u1', auth='rr_k', userToken='rr_k')
    info.apps = [app, tile]

    # Step 2: model_dump serializes against the TypedDict too; nothing is dropped there either
    assert info.to_connect_result()['apps'] == [app, tile]
    assert info.to_push_result()['apps'] == [app, tile]


def test_an_app_that_declares_no_shells_keeps_a_null_shell_filter():
    """``shells: None`` (``resolve_app_pins`` for a manifest without it) validates and means every shell."""
    # Step 1: the entry as the server sends it for an app whose manifest names no shells
    app = {**_app_entry(), 'shells': None}
    info = AccountInfo(userId='u1', auth='rr_k', userToken='rr_k', apps=[app])

    # Step 2: the null is kept, so a client reads "every shell" rather than a missing key
    assert info.to_push_result()['apps'][0]['shells'] is None
