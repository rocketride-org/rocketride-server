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

"""Unit tests for ai.account.pipe_deploy: the publish row source.

ONE read of the one publish table per project (plan 10.1, C.17); the slots
come back in the caller's order. A failing store raises; a name is never
reported absent because the database was down (audit 2026-11-12).
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import ai.account.pipe_deploy as pipe_deploy_mod
from ai.account import account as account_singleton
from ai.account.audience import PUBLIC_AUDIENCE
from ai.account.pipe_deploy import pipe_catalog_row, publish_rows, resolve_pipe_version


def _row(audience, version=1, state='enabled', artifact_state='ready', billing='', build=None):
    """One publish row as publish_of_app answers it; ``build`` its version's build status, when it records one."""
    row = {
        'kind': 'pipe',
        'audience': audience,
        'version': version,
        'state': state,
        'artifactState': artifact_state,
        'billingTeamId': billing,
    }
    if build is not None:
        row['artifactBuild'] = build
    return row


@pytest.mark.asyncio
async def test_a_failing_publish_read_raises_instead_of_reading_as_no_rows():
    """publish_of_app failing is the caller's error, not an empty row set."""
    account = AsyncMock()
    account.publish_of_app = AsyncMock(side_effect=RuntimeError('db down'))

    with pytest.raises(RuntimeError, match='db down'):
        await publish_rows(account, 'org-1', 'docBrain', ['=team/team-1'])


@pytest.mark.asyncio
async def test_one_read_answers_every_slot_in_the_callers_order():
    """The project's rows are read ONCE; the slots asked for come back in order."""
    account = AsyncMock()
    account.publish_of_app = AsyncMock(
        return_value=[
            _row({'type': 'public', 'id': ''}, version=3, artifact_state='ready'),
            _row({'type': 'team', 'id': 'team-1'}, version=2, billing='team-1'),
            _row({'type': 'user', 'id': 'u-1'}, version=1, artifact_state='private', billing='team-home'),
            _row({'type': 'team', 'id': 'team-9'}, version=2),
        ]
    )

    rows = await publish_rows(account, 'org-1', 'docBrain', ['=user/u-1', '=team/team-1', PUBLIC_AUDIENCE])

    account.publish_of_app.assert_awaited_once_with('org-1', 'pipe', 'docBrain')
    assert [(r.slot, r.version, r.artifact_state, r.billing_team_id) for r in rows] == [
        ('=user/u-1', 1, 'private', 'team-home'),
        ('=team/team-1', 2, 'ready', 'team-1'),
        (PUBLIC_AUDIENCE, 3, 'ready', ''),
    ]
    assert all(r.kind == 'pipe' and r.org_id == 'org-1' and r.project_id == 'docBrain' for r in rows)


@pytest.mark.asyncio
async def test_a_slot_without_a_row_yields_nothing():
    """A team that holds no publication of the name is skipped, not an error."""
    account = AsyncMock()
    account.publish_of_app = AsyncMock(return_value=[_row({'type': 'team', 'id': 'team-1'})])

    rows = await publish_rows(account, 'org-1', 'docBrain', ['=team/team-2', PUBLIC_AUDIENCE])

    assert rows == []


# ==== The catalog row (plan 9, C.17b) ==========================================

LISTED_ENTRY = {
    'version': 3,
    'metadata': {
        'manifest': {
            'name': 'Doc Brain',
            'description': 'Reads',
            'defaultSource': 'webhook_1',
            'tagline': 'Reads documents',
            'categories': ['documents'],
            'tags': ['ocr'],
            'icon': 'icon.svg',
            'readme': 'docs/README.md',
            'links': {'homepage': 'https://example.com'},
            'mode': 'subscription',
            'billing': {'plans': [{'nickname': 'Pro'}]},
        }
    },
}


def test_a_listed_version_is_a_catalog_row_with_versioned_urls():
    """The app row's field names (pricing surfaces as ``mode`` alone, like an app row; the plans
    stay on the manifest for the approve path); icon and readme are the version's immutable URLs.
    """
    assert pipe_catalog_row('acme.docBrain', LISTED_ENTRY) == {
        'id': 'acme.docBrain',
        'name': 'Doc Brain',
        'publisher': 'acme',
        'description': 'Reads',
        'defaultSource': 'webhook_1',
        'tagline': 'Reads documents',
        'categories': ['documents'],
        'tags': ['ocr'],
        'links': {'homepage': 'https://example.com'},
        'mode': 'subscription',
        'version': 3,
        'icon': '/pipelines/acme.docBrain/v3/icon.svg',
        'readme': '/pipelines/acme.docBrain/v3/docs/README.md',
    }


def test_a_catalog_row_carries_what_its_version_uses_and_nothing_where_none_was_recorded():
    """The README's "What this agent uses" reads the version's record; a version without one says nothing."""
    from ai.account.pipe_deploy import pipe_catalog_entry

    use = {'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'settings': {}, 'platformNode': True}
    entry = {**LISTED_ENTRY, 'metadata': {**LISTED_ENTRY['metadata'], 'uses': [use]}}

    assert pipe_catalog_row('acme.docBrain', entry)['uses'] == [use]
    assert pipe_catalog_entry('acme.docBrain', entry, 'public')['uses'] == [use]
    assert 'uses' not in pipe_catalog_row('acme.docBrain', LISTED_ENTRY)


def test_an_undeclared_icon_and_readme_are_omitted_from_the_row():
    manifest = {**LISTED_ENTRY['metadata']['manifest'], 'icon': '', 'readme': ''}
    row = pipe_catalog_row('acme.docBrain', {'version': 3, 'metadata': {'manifest': manifest}})
    assert 'icon' not in row and 'readme' not in row


def test_a_picker_entry_carries_the_about_of_its_version():
    """The Playground's About reads ``readme`` and ``icon`` off the entry: both are the version's immutable URLs."""
    row = {
        'appId': 'acme.docBrain',
        'version': 3,
        'snapshot': {
            'name': 'Doc Brain',
            'tagline': 'Reads documents',
            'iconPath': 'icon.svg',
            'readmePath': 'docs/README.md',
        },
    }

    entry = pipe_deploy_mod._picker_entry(row, 'public')

    assert (entry['readme'], entry['icon'], entry['tagline']) == (
        '/pipelines/acme.docBrain/v3/docs/README.md',
        '/pipelines/acme.docBrain/v3/icon.svg',
        'Reads documents',
    )

    # A version that declares neither shows the tagline: the entry carries no URL for them
    bare = pipe_deploy_mod._picker_entry({**row, 'snapshot': {'name': 'Doc Brain'}}, 'public')
    assert 'readme' not in bare and 'icon' not in bare


def test_an_unlisted_version_has_no_catalog_row():
    """A dict deploy without a store block: the backends' synthesized name-only manifest lists nothing."""
    assert pipe_catalog_row('acme.docBrain', {'version': 3, 'metadata': {'manifest': {'name': 'Doc Brain'}}}) is None
    assert pipe_catalog_row('acme.docBrain', {'version': 3, 'metadata': {}}) is None
    assert pipe_catalog_row('acme.docBrain', {'version': 3}) is None


# ==== The serving resolver =====================================================


def _pin_row(version=3, artifact_state='ready', state='enabled'):
    return _row({'type': 'public', 'id': ''}, version=version, state=state, artifact_state=artifact_state)


@pytest.mark.asyncio
async def test_anonymous_resolution_is_the_publishers_public_row_alone(monkeypatch):
    """No caller: the publisher org is found through the developer id, and only a 'ready' public row serves."""
    monkeypatch.setattr(account_singleton, 'get_org_of_developer_id', AsyncMock(return_value='org-9'), raising=False)
    monkeypatch.setattr(account_singleton, 'publish_of_app', AsyncMock(return_value=[_pin_row()]), raising=False)

    pin = await resolve_pipe_version(None, 'acme.docBrain')

    assert (pin.rung, pin.version, pin.deployment.org_id) == ('public', 3, 'org-9')
    account_singleton.publish_of_app.assert_awaited_once_with('org-9', 'pipe', 'acme.docBrain')

    monkeypatch.setattr(
        account_singleton, 'publish_of_app', AsyncMock(return_value=[_pin_row(artifact_state='submit')])
    )
    assert await resolve_pipe_version(None, 'acme.docBrain') is None


@pytest.mark.asyncio
async def test_a_row_carries_its_versions_build_status():
    account = AsyncMock()
    account.publish_of_app = AsyncMock(
        return_value=[_row(PUBLIC, build='failed'), _row({'type': 'team', 'id': 'team-1'}, version=2)]
    )

    rows = await publish_rows(account, 'org-1', 'docBrain', [PUBLIC_AUDIENCE, '=team/team-1'])

    assert [(r.version, r.artifact_build) for r in rows] == [(1, 'failed'), (2, '')]


def _version(build=None, kind='pipe', version=1):
    """A registry entry; ``build`` its recorded build status, when it records one."""
    entry = {'version': version, 'kind': kind, 'state': 'ready'}
    if build is not None:
        entry['metadata'] = {'build': {'status': build}}
    return entry


@pytest.mark.parametrize(
    'entries, incomplete',
    [
        ([_version('failed')], 'failed'),
        ([_version('seeding', kind='node')], 'seeding'),
        ([_version('ok')], ''),
        ([_version()], ''),
        # An app's build is the app door's; a version the registry does not list is no business of this check
        ([_version('running', kind='app')], ''),
        ([_version('failed', version=2)], ''),
    ],
)
def test_the_incomplete_build_of_a_listed_version(entries, incomplete):
    assert pipe_deploy_mod.incomplete_build_of(entries, 1) == incomplete


@pytest.mark.parametrize(
    'state, build, serves',
    [
        ('ready', '', True),
        ('ready', 'ok', True),
        ('ready', 'failed', False),
        ('ready', 'seeding', False),
        ('failed', '', False),
    ],
)
def test_a_pipe_versions_bytes_are_served_only_when_its_files_were_all_stored(state, build, serves):
    from ai.account.app_deploy import _version_serves

    assert _version_serves('pipe', state, build) is serves


@pytest.mark.asyncio
@pytest.mark.parametrize('build, serves', [('seeding', False), ('failed', False), ('ok', True), (None, True)])
async def test_a_seeded_pipe_serves_only_once_its_files_were_all_stored(monkeypatch, build, serves):
    """A rung set on a seeded version whose build did not end 'ok' serves nothing; a version with no build does."""
    monkeypatch.setattr(account_singleton, 'get_org_of_developer_id', AsyncMock(return_value='org-9'), raising=False)
    monkeypatch.setattr(
        account_singleton,
        'publish_of_app',
        AsyncMock(return_value=[_row(PUBLIC, version=3, build=build)]),
        raising=False,
    )

    pin = await resolve_pipe_version(None, 'acme.docBrain')

    assert (pin.version if pin else None) == (3 if serves else None)


@pytest.mark.asyncio
async def test_an_incomplete_seed_on_one_rung_leaves_the_next_rung_to_answer(monkeypatch):
    """@me points at a failed seed: the caller's @org row answers, as for any rung that does not serve."""
    caller = _caller()
    monkeypatch.setattr(
        account_singleton,
        'publish_of_app',
        AsyncMock(return_value=[_row(ME, version=2, build='failed'), _row(ORG, version=1, build='ok')]),
        raising=False,
    )

    pins = await pipe_deploy_mod.resolve_pins('pipe', caller, 'acme.docBrain')

    assert (pins.first.rung, pins.first.version) == ('org', 1)


@pytest.mark.asyncio
async def test_a_caller_gets_the_first_pin_and_a_bad_name_is_nothing(monkeypatch):
    """Authenticated: resolve_pins answers; a malformed name or a source address is a None, never an error."""
    first = SimpleNamespace(version=2)
    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(return_value=SimpleNamespace(first=first)))
    info = SimpleNamespace(userId='u1')

    assert await resolve_pipe_version(info, 'acme.docBrain') is first
    assert await resolve_pipe_version(info, 'acme.docBrain.chat') is None
    assert await resolve_pipe_version(info, 'not a name') is None
    assert await resolve_pipe_version(None, 'acme') is None


@pytest.mark.asyncio
async def test_a_rejected_caller_is_nothing_but_a_failing_store_raises(monkeypatch):
    """The caller's own faults (scope, team) answer None; a storage error is never a 'not found'."""
    info = SimpleNamespace(userId='u1')
    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(side_effect=PermissionError('scope')))
    assert await resolve_pipe_version(info, 'acme.docBrain') is None

    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(side_effect=RuntimeError('db down')))
    with pytest.raises(RuntimeError, match='db down'):
        await resolve_pipe_version(info, 'acme.docBrain')


# ==== The picker's walk (plan 3.6, C.16c) ======================================


def _caller(endpoints=None, teams=('team-a', 'team-b'), order=('team-b', 'team-a')):
    """A signed-in caller of org-1 (developer ``acme``) with a team order."""
    return SimpleNamespace(
        userId='u-1',
        endpoints=endpoints,
        teamOrder=list(order),
        organization={
            'id': 'org-1',
            'developerId': 'acme',
            'teams': [{'id': t, 'name': t.replace('team-', 'Team ').upper()} for t in teams],
        },
    )


def _pub(
    name, audience, *, org='org-1', version=1, state='enabled', artifact_state='private', snapshot=None, build=None
):
    """One publish row as publish_list answers it."""
    return {
        **({'artifactBuild': build} if build is not None else {}),
        'orgId': org,
        'projectId': name,
        'appId': name,
        'kind': 'pipe',
        'audience': audience,
        'version': version,
        'state': state,
        'artifactState': artifact_state,
        'snapshot': snapshot if snapshot is not None else {'name': name.split('.')[-1]},
    }


ME = {'type': 'user', 'id': 'u-1'}
TEAM_A = {'type': 'team', 'id': 'team-a'}
TEAM_B = {'type': 'team', 'id': 'team-b'}
PUBLIC = {'type': 'public', 'id': ''}
ORG = {'type': 'org', 'id': 'org-1'}


@pytest.mark.asyncio
async def test_own_publications_walk_me_then_teams_in_team_order_each_pipe_once():
    """@me first, then the team order (team-b before team-a); a pipe is listed at the rung that answers it."""
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[
            _pub('acme.alpha', TEAM_A),
            _pub('acme.shared', TEAM_A, version=4),
            _pub('acme.shared', TEAM_B, version=2),
            _pub('acme.mine', ME, version=7),
            _pub('acme.shared', ME, version=9),
            _pub('acme.beta', TEAM_B),
        ]
    )

    entries = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    # One read, own slots only: the store is never walked here
    account.publish_list.assert_awaited_once_with('org-1', 'pipe', [ME, TEAM_B, TEAM_A, ORG])
    assert [(e['pipe'], e['rung'], e['version']) for e in entries] == [
        ('acme.mine', 'me', 7),
        ('acme.shared', 'me', 9),
        ('acme.beta', 'team', 1),
        ('acme.alpha', 'team', 1),
    ]
    beta = entries[2]
    assert beta == {
        'kind': 'pipe',
        'id': 'acme.beta',
        'pipe': 'acme.beta',
        'name': 'beta',
        'publisher': 'acme',
        'description': '',
        'rung': 'team',
        'version': 1,
        'teamId': 'team-b',
        'teamName': 'TEAM B',
    }


@pytest.mark.asyncio
async def test_own_publications_skip_rows_that_do_not_serve_and_rows_of_other_orgs():
    """A disabled or failed row is not listed; a row of another org (global user keys) never is."""
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[
            _pub('acme.off', TEAM_A, state='disabled'),
            _pub('acme.broken', TEAM_A, artifact_state='failed'),
            _pub('zeta.elsewhere', ME, org='org-9'),
            _pub('acme.ok', TEAM_A, artifact_state='submit'),
        ]
    )

    entries = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert [e['pipe'] for e in entries] == ['acme.ok']


@pytest.mark.asyncio
async def test_own_publications_skip_a_seeded_version_whose_files_were_not_all_stored():
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[
            _pub('acme.seeding', TEAM_A, build='seeding'),
            _pub('acme.failed', TEAM_A, build='failed'),
            _pub('acme.seeded', TEAM_A, build='ok'),
            _pub('acme.uploaded', TEAM_A),
        ]
    )

    entries = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert [e['pipe'] for e in entries] == ['acme.seeded', 'acme.uploaded']


@pytest.mark.asyncio
async def test_a_scoped_key_lists_its_frozen_team_and_only_the_pipes_it_may_call():
    """A key with an endpoints scope probes its one team and drops the pipes outside the scope."""
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[_pub('acme.allowed', TEAM_A), _pub('acme.other', TEAM_A), _pub('acme.mine', ME)]
    )
    caller = _caller(endpoints=['acme.allowed.*'], teams=('team-a',), order=('team-a',))

    entries = await pipe_deploy_mod.own_pipe_publications(account, caller)

    account.publish_list.assert_awaited_once_with('org-1', 'pipe', [ME, TEAM_A, ORG])
    assert [e['pipe'] for e in entries] == ['acme.allowed']


@pytest.mark.asyncio
async def test_own_publications_refuse_an_anonymous_caller_and_raise_a_failing_store():
    """No caller is a refusal; a store failure is the caller's error, never an empty list."""
    account = AsyncMock()
    with pytest.raises(PermissionError):
        await pipe_deploy_mod.own_pipe_publications(account, None)

    account.publish_list = AsyncMock(side_effect=RuntimeError('db down'))
    with pytest.raises(RuntimeError, match='db down'):
        await pipe_deploy_mod.own_pipe_publications(account, _caller())


@pytest.mark.asyncio
async def test_the_store_is_searched_never_listed():
    """A blank term is refused before any read: no request answers the whole public rung."""
    account = AsyncMock()
    account.publish_list = AsyncMock(return_value=[])
    for blank in ('', '   ', None):
        with pytest.raises(ValueError, match='searched, never listed'):
            await pipe_deploy_mod.search_public_pipes(account, _caller(), blank)
    account.publish_list.assert_not_awaited()
    with pytest.raises(PermissionError):
        await pipe_deploy_mod.search_public_pipes(account, None, 'docs')


@pytest.mark.asyncio
async def test_a_store_search_matches_serving_public_rows_by_name_description_or_id():
    """Case-insensitive substring over the registry name and the snapshot; only 'ready' public rows serve."""
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[
            _pub('zeta.docBrain', PUBLIC, org='org-9', artifact_state='ready', snapshot={'name': 'Doc Brain'}),
            _pub(
                'omega.reader',
                PUBLIC,
                org='org-7',
                artifact_state='ready',
                snapshot={'name': 'Reader', 'description': 'Reads DOCS aloud'},
            ),
            _pub('beta.docsInReview', PUBLIC, artifact_state='submit', snapshot={'name': 'Docs in review'}),
            _pub('gamma.weather', PUBLIC, artifact_state='ready', snapshot={'name': 'Weather'}),
            _pub('delta.docsOff', PUBLIC, artifact_state='ready', state='disabled'),
        ]
    )

    entries = await pipe_deploy_mod.search_public_pipes(account, _caller(), '  Doc ')

    account.publish_list.assert_awaited_once_with('org-1', 'pipe', [PUBLIC])
    assert [(e['pipe'], e['rung'], e['name']) for e in entries] == [
        ('zeta.docBrain', 'public', 'Doc Brain'),
        ('omega.reader', 'public', 'Reader'),
    ]
    assert entries[1]['description'] == 'Reads DOCS aloud'
    assert 'teamId' not in entries[0]


@pytest.mark.asyncio
async def test_a_store_search_respects_a_keys_endpoints_scope():
    """A scoped key finds only the public pipes its scope names."""
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[
            _pub('zeta.docA', PUBLIC, artifact_state='ready'),
            _pub('zeta.docB', PUBLIC, artifact_state='ready'),
        ]
    )

    entries = await pipe_deploy_mod.search_public_pipes(account, _caller(endpoints=['zeta.docB.chat']), 'doc')

    assert [e['pipe'] for e in entries] == ['zeta.docB']


# ==== The Catalog and the desktop (plan 9.1, Step 6b.4) ========================


def _listed(version, name='Support Bot', **manifest):
    """A registry entry whose version was deployed with a store block (listed)."""
    return {
        'version': version,
        'metadata': {'manifest': {'name': name, 'mode': 'free', 'categories': ['support'], **manifest}},
    }


def _unlisted(version):
    """A registry entry deployed as a plain dict: the backends' name-only manifest."""
    return {'version': version, 'metadata': {'manifest': {'name': 'Plain'}}}


@pytest.mark.parametrize(
    ('entries', 'version', 'expected'),
    [
        ([{'version': 3, 'state': 'failed'}], 3, True),
        ([{'version': 3, 'state': 'ready'}, {'version': 2, 'state': 'failed'}], 3, False),
        ([{'version': 2, 'state': 'failed'}], 3, False),
        ([{'version': '3', 'state': 'failed'}], 3, True),
        ([], 3, False),
    ],
)
def test_a_version_deploy_failed_only_when_its_own_entry_is_failed(entries, version, expected):
    """Only the asked version's own entry decides; an unlisted version did not fail."""
    assert pipe_deploy_mod.version_deploy_failed(entries, version) is expected


def test_the_host_app_is_one_named_constant():
    """Every agent tile opens rocketride.playground (G2): one constant, never chosen per pipe."""
    from ai.constants import CONST_PIPE_HOST_APP_ID

    assert CONST_PIPE_HOST_APP_ID == 'rocketride.playground'
    assert pipe_deploy_mod.CONST_PIPE_HOST_APP_ID is CONST_PIPE_HOST_APP_ID


def test_the_kind_lookup_a_pipe_row_is_a_pipe_an_app_row_an_app_an_unknown_name_an_app():
    """The desktop's kinds are the name rows' (G2): only a 'pipe' row makes an entry a pipe."""
    kinds = {'acme.supportBot': 'pipe', 'rocketride.playground': 'app', 'acme.someNode': 'node'}
    assert pipe_deploy_mod.desktop_kind(kinds, 'acme.supportBot') == 'pipe'
    assert pipe_deploy_mod.desktop_kind(kinds, 'rocketride.playground') == 'app'
    assert pipe_deploy_mod.desktop_kind(kinds, 'acme.unknown') == 'app'
    assert pipe_deploy_mod.desktop_kind(kinds, 'acme.someNode') == 'app'


def test_a_catalog_entry_is_the_catalog_row_with_its_launcher():
    """kind, address and host ride the row; the registry number is dropped (no semver, no MF remote)."""
    entry = pipe_deploy_mod.pipe_catalog_entry('acme.supportBot', _listed(4, icon='icon.svg'), 'me')

    assert entry == {
        'id': 'acme.supportBot',
        'name': 'Support Bot',
        'publisher': 'acme',
        'description': '',
        'defaultSource': '',
        'tagline': '',
        'categories': ['support'],
        'tags': [],
        'links': {},
        'mode': 'free',
        'icon': '/pipelines/acme.supportBot/v4/icon.svg',
        'kind': 'pipe',
        'pipe': 'acme.supportBot',
        'hostAppId': 'rocketride.playground',
        'moduleId': 'rocketride_playground',
        'rung': 'personal',
        'public': False,
        'appStatus': 'free',
        'onDesktop': False,
    }
    assert 'registryVersion' not in entry and 'version' not in entry
    public = pipe_deploy_mod.pipe_catalog_entry('acme.supportBot', _listed(4), 'public')
    assert (public['rung'], public['public']) == ('public', True)


def test_an_unlisted_or_missing_version_is_no_catalog_entry():
    assert pipe_deploy_mod.pipe_catalog_entry('acme.supportBot', _unlisted(4), 'team') is None
    assert pipe_deploy_mod.pipe_catalog_entry('acme.supportBot', None, 'team') is None


def _pin(org='org-1', name='acme.supportBot', version=4, rung='team'):
    """A serving pin as resolve_pins answers it."""
    return SimpleNamespace(
        rung=rung,
        version=version,
        deployment=SimpleNamespace(org_id=org, team_id='=team/team-b', project_id=name),
    )


@pytest.mark.asyncio
async def test_a_reachable_pipe_is_its_answering_versions_entry(monkeypatch):
    """The one resolver picks the rung and version; that version's listing is the entry."""
    resolve = AsyncMock(return_value=SimpleNamespace(first=_pin(org='org-9', version=6, rung='public')))
    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', resolve)
    account = AsyncMock()
    account.deployments_versions = AsyncMock(return_value=[_listed(7), _listed(6, name='Six')])
    caller = _caller()

    entry = await pipe_deploy_mod.reachable_pipe_entry(account, caller, 'zeta.supportBot')

    resolve.assert_awaited_once_with('pipe', caller, 'zeta.supportBot')
    account.deployments_versions.assert_awaited_once_with('org-9', 'zeta.supportBot')
    assert (entry['id'], entry['name'], entry['rung'], entry['hostAppId']) == (
        'zeta.supportBot',
        'Six',
        'public',
        'rocketride.playground',
    )


@pytest.mark.asyncio
async def test_an_unreachable_pipe_is_nothing_and_a_failing_store_raises(monkeypatch):
    """No pin, an unlisted version, a source address, a scope refusal: None. A store failure raises."""
    account = AsyncMock()
    account.deployments_versions = AsyncMock(return_value=[_unlisted(4)])
    caller = _caller()

    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(return_value=SimpleNamespace(first=None)))
    assert await pipe_deploy_mod.reachable_pipe_entry(account, caller, 'acme.supportBot') is None

    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(return_value=SimpleNamespace(first=_pin())))
    assert await pipe_deploy_mod.reachable_pipe_entry(account, caller, 'acme.supportBot') is None

    for bad in ('acme.supportBot.chat', 'acme', 'not a name'):
        assert await pipe_deploy_mod.reachable_pipe_entry(account, caller, bad) is None

    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(side_effect=PermissionError('scope')))
    assert await pipe_deploy_mod.reachable_pipe_entry(account, caller, 'acme.supportBot') is None

    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pins', AsyncMock(side_effect=RuntimeError('db down')))
    with pytest.raises(RuntimeError, match='db down'):
        await pipe_deploy_mod.reachable_pipe_entry(account, caller, 'acme.supportBot')


def _catalog_account(own_rows, public_rows, versions):
    """An account whose publish table answers the own slots and the store, and whose registry holds ``versions``.

    ``versions`` maps ``(org_id, name)`` to that pipe's entries, or to an exception the registry raises on any read.
    """
    account = AsyncMock()

    async def publish_list(org_id, kind, audiences):
        has_public = PUBLIC in audiences
        has_own = any(a != PUBLIC for a in audiences)
        out = []
        if has_own:
            out.extend(own_rows)
        if has_public:
            out.extend(public_rows)
        return out

    async def deployments_versions(org_id, name):
        found = versions.get((org_id, name))
        if isinstance(found, Exception):
            raise found
        return list(found or [])

    async def deployments_version_entries(wanted):
        found = {}
        for org_id, name, version in wanted:
            entries = versions.get((org_id, name))
            if isinstance(entries, Exception):
                raise entries
            for entry in entries or []:
                if entry.get('version') == version:
                    found[(org_id, name, version)] = entry
        return found

    account.publish_list = AsyncMock(side_effect=publish_list)
    account.deployments_versions = AsyncMock(side_effect=deployments_versions)
    account.deployments_version_entries = AsyncMock(side_effect=deployments_version_entries)
    return account


@pytest.mark.asyncio
async def test_the_catalog_lists_own_rungs_then_the_store_each_pipe_once_at_its_answering_rung():
    """@me, then @team in team order, then @public of every org; a pipe answered by a nearer rung is not listed again."""
    account = _catalog_account(
        own_rows=[_pub('acme.teamPipe', TEAM_A, version=2), _pub('acme.mine', ME, version=3)],
        public_rows=[
            _pub('acme.mine', PUBLIC, version=1, artifact_state='ready'),
            _pub('zeta.storePipe', PUBLIC, org='org-9', version=5, artifact_state='ready'),
            _pub('zeta.inReview', PUBLIC, org='org-9', version=1, artifact_state='submit'),
        ],
        versions={
            ('org-1', 'acme.mine'): [_listed(3, name='Mine'), _listed(1, name='Mine v1')],
            ('org-1', 'acme.teamPipe'): [_listed(2, name='Team pipe')],
            ('org-9', 'zeta.storePipe'): [_listed(5, name='Store pipe')],
            ('org-9', 'zeta.inReview'): [_listed(1, name='In review')],
        },
    )

    entries = await pipe_deploy_mod.catalog_pipe_entries(account, _caller())

    assert [(e['id'], e['name'], e['rung'], e['public']) for e in entries] == [
        ('acme.mine', 'Mine', 'personal', False),
        ('acme.teamPipe', 'Team pipe', 'team', False),
        ('zeta.storePipe', 'Store pipe', 'public', True),
    ]
    assert all(
        e['kind'] == 'pipe' and e['pipe'] == e['id'] and e['hostAppId'] == 'rocketride.playground' for e in entries
    )


@pytest.mark.asyncio
async def test_the_catalog_never_shows_an_unlisted_version_or_one_the_registry_does_not_hold():
    """A plain dict deploy is no listing, and a published version missing from the registry is left off."""
    account = _catalog_account(
        own_rows=[_pub('acme.plain', TEAM_A)],
        public_rows=[
            _pub('zeta.gone', PUBLIC, org='org-9', version=4, artifact_state='ready'),
            _pub('zeta.fine', PUBLIC, org='org-9', artifact_state='ready'),
        ],
        versions={
            ('org-1', 'acme.plain'): [_unlisted(1)],
            ('org-9', 'zeta.gone'): [_listed(3, name='An older version')],
            ('org-9', 'zeta.fine'): [_listed(1, name='Fine')],
        },
    )

    entries = await pipe_deploy_mod.catalog_pipe_entries(account, _caller())

    assert [e['id'] for e in entries] == ['zeta.fine']


@pytest.mark.asyncio
async def test_the_catalog_reads_the_registry_once_for_the_whole_listing():
    """R16: one batched registry read however many pipes are listed, never one read per pipe."""
    account = _catalog_account(
        own_rows=[_pub('acme.mine', ME, version=3), _pub('acme.teamPipe', TEAM_A, version=2)],
        public_rows=[_pub(f'zeta.store{n}', PUBLIC, org='org-9', artifact_state='ready') for n in range(5)],
        versions={
            ('org-1', 'acme.mine'): [_listed(3, name='Mine')],
            ('org-1', 'acme.teamPipe'): [_listed(2, name='Team pipe')],
            **{('org-9', f'zeta.store{n}'): [_listed(1, name=f'Store {n}')] for n in range(5)},
        },
    )

    entries = await pipe_deploy_mod.catalog_pipe_entries(account, _caller())

    # Seven pipes listed through one publish_list and one batched registry read
    assert len(entries) == 7
    account.publish_list.assert_awaited_once()
    account.deployments_version_entries.assert_awaited_once()
    account.deployments_versions.assert_not_awaited()
    (wanted,) = account.deployments_version_entries.await_args.args
    assert ('org-1', 'acme.mine', 3) in wanted and ('org-9', 'zeta.store4', 1) in wanted


@pytest.mark.asyncio
async def test_a_registry_that_cannot_be_read_leaves_the_agents_off():
    """The one read fails: no agent is listed (logged), and the Catalog does not fail."""
    account = _catalog_account(
        own_rows=[],
        public_rows=[_pub('zeta.fine', PUBLIC, org='org-9', artifact_state='ready')],
        versions={('org-9', 'zeta.fine'): RuntimeError('registry down')},
    )

    assert await pipe_deploy_mod.catalog_pipe_entries(account, _caller()) == []


@pytest.mark.asyncio
async def test_the_catalog_keeps_a_keys_scope_and_gives_a_stray_duplicate_to_the_lowest_org():
    """A scoped key lists only what it may call; two orgs' public rows of one name: the lowest org id answers."""
    account = _catalog_account(
        own_rows=[],
        public_rows=[
            _pub('zeta.dup', PUBLIC, org='org-9', version=2, artifact_state='ready'),
            _pub('zeta.dup', PUBLIC, org='org-3', version=1, artifact_state='ready'),
            _pub('zeta.hidden', PUBLIC, org='org-3', artifact_state='ready'),
        ],
        versions={
            ('org-3', 'zeta.dup'): [_listed(1, name='From org 3')],
            ('org-9', 'zeta.dup'): [_listed(2, name='From org 9')],
            ('org-3', 'zeta.hidden'): [_listed(1)],
        },
    )

    entries = await pipe_deploy_mod.catalog_pipe_entries(
        account, _caller(endpoints=['zeta.dup.*'], teams=('team-a',), order=('team-a',))
    )

    assert [(e['id'], e['name']) for e in entries] == [('zeta.dup', 'From org 3')]


@pytest.mark.asyncio
async def test_the_catalog_refuses_an_anonymous_caller_and_raises_a_failing_publish_table():
    with pytest.raises(PermissionError):
        await pipe_deploy_mod.catalog_pipe_entries(AsyncMock(), None)
    account = AsyncMock()
    account.publish_list = AsyncMock(side_effect=RuntimeError('db down'))
    with pytest.raises(RuntimeError, match='db down'):
        await pipe_deploy_mod.catalog_pipe_entries(account, _caller())


@pytest.mark.asyncio
async def test_desktop_tiles_are_the_pipe_names_the_caller_still_reaches():
    """One kind lookup; app names and unknown names are skipped, an unreachable pipe has no tile, order is kept.

    ``acme.gone`` has no publication left; ``acme.broken``'s registry cannot be read, so the batch falls back to one
    version at a time and only that pipe is left off.
    """
    account = _catalog_account(
        own_rows=[_pub('acme.a', ME, version=1), _pub('acme.b', ME, version=2), _pub('acme.broken', ME, version=1)],
        public_rows=[],
        versions={
            ('org-1', 'acme.a'): [_listed(1, name='A')],
            ('org-1', 'acme.b'): [_listed(2, name='B')],
            ('org-1', 'acme.broken'): RuntimeError('db down'),
        },
    )
    account.deployments_kinds = AsyncMock(
        return_value={
            'acme.b': 'pipe',
            'rocketride.playground': 'app',
            'acme.a': 'pipe',
            'acme.gone': 'pipe',
            'acme.broken': 'pipe',
        }
    )

    tiles = await pipe_deploy_mod.desktop_pipe_tiles(
        account,
        _caller(),
        ['acme.b', 'rocketride.playground', 'acme.unknown', 'acme.gone', 'acme.broken', 'acme.a', 'acme.b'],
    )

    account.deployments_kinds.assert_awaited_once_with(
        'org-1', ['acme.b', 'rocketride.playground', 'acme.unknown', 'acme.gone', 'acme.broken', 'acme.a']
    )
    assert [(t['id'], t['name'], t['kind'], t['onDesktop']) for t in tiles] == [
        ('acme.b', 'B', 'pipe', True),
        ('acme.a', 'A', 'pipe', True),
    ]
    account.publish_list.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_empty_desktop_or_a_caller_without_an_org_has_no_tiles_and_no_lookup():
    account = AsyncMock()
    assert await pipe_deploy_mod.desktop_pipe_tiles(account, _caller(), []) == []
    no_org = SimpleNamespace(userId='u-1', endpoints=None, teamOrder=[], organization=None)
    assert await pipe_deploy_mod.desktop_pipe_tiles(account, no_org, ['acme.a']) == []
    account.deployments_kinds.assert_not_awaited()


@pytest.mark.asyncio
async def test_desktop_pipe_tiles_batches_publish_and_version_reads():
    """R01-C07-03-b1: resolving M desktop pipes uses 1 kinds + 1 publish_list + 1 version_entries call."""
    names = [f'acme.pipe{i}' for i in range(6)] + ['zeta.public0', 'rocketride.playground']
    account = _catalog_account(
        own_rows=[_pub(f'acme.pipe{i}', ME, version=2) for i in range(6)],
        public_rows=[
            _pub('acme.pipe0', PUBLIC, org='org-1', version=1, artifact_state='ready'),
            _pub('zeta.public0', PUBLIC, org='org-9', version=3, artifact_state='ready'),
        ],
        versions={
            **{
                ('org-1', f'acme.pipe{i}'): [_listed(2, name=f'Own {i}'), _listed(1, name=f'Pub {i}')] for i in range(6)
            },
            ('org-9', 'zeta.public0'): [_listed(3, name='Public Zero')],
        },
    )
    account.deployments_kinds = AsyncMock(
        return_value={**{n: 'pipe' for n in names if n != 'rocketride.playground'}, 'rocketride.playground': 'app'}
    )
    account.publish_of_app = AsyncMock()

    tiles = await pipe_deploy_mod.desktop_pipe_tiles(account, _caller(), names)

    assert [t['id'] for t in tiles] == [f'acme.pipe{i}' for i in range(6)] + ['zeta.public0']
    assert tiles[0]['name'] == 'Own 0' and tiles[0]['rung'] == 'personal'
    assert tiles[-1]['name'] == 'Public Zero' and tiles[-1]['rung'] == 'public'
    assert all(t['onDesktop'] is True for t in tiles)
    account.deployments_kinds.assert_awaited_once()
    account.publish_list.assert_awaited_once()
    account.deployments_version_entries.assert_awaited_once()
    account.publish_of_app.assert_not_awaited()
    account.deployments_versions.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_pins_own_namespace_reads_publish_rows_once(monkeypatch):
    """R01-C07-03-b1: own-namespace resolve_pins fetches own rungs and @public in one publish_of_app call."""
    import ai.account as account_pkg

    account = AsyncMock()
    account.publish_of_app = AsyncMock(
        return_value=[
            _pub('acme.mine', ME, version=2),
            _pub('acme.mine', PUBLIC, org='org-1', version=1, artifact_state='ready'),
        ]
    )
    monkeypatch.setattr(account_pkg, 'account', account)

    pins = await pipe_deploy_mod.resolve_pins('pipe', _caller(), 'acme.mine')

    assert [(p.rung, p.version) for p in pins.pins] == [('me', 2), ('public', 1)]
    account.publish_of_app.assert_awaited_once()


@pytest.mark.asyncio
async def test_desktop_pipe_tiles_falls_back_when_batch_publish_or_version_read_fails(monkeypatch):
    """An unreadable unrelated project during batch reads must not suppress healthy desktop tiles."""
    import ai.account as account_pkg

    names = ['acme.good', 'acme.bad']
    account = _catalog_account(
        own_rows=[_pub('acme.good', ME, version=2)],
        public_rows=[],
        versions={('org-1', 'acme.good'): [_listed(2, name='Good Pipe')]},
    )
    account.deployments_kinds = AsyncMock(return_value={'acme.good': 'pipe', 'acme.bad': 'pipe'})
    account.publish_list = AsyncMock(side_effect=OSError('corrupt sibling project'))

    bad_publish_reads: list[tuple[str, str, str]] = []

    async def publish_of_app(org_id, kind, app_id):
        if app_id == 'acme.bad':
            bad_publish_reads.append((org_id, kind, app_id))
            raise OSError('unreadable bad project')
        return [_pub('acme.good', ME, version=2)]

    async def deployments_versions(org_id, app_id):
        if app_id == 'acme.good':
            return [_listed(2, name='Good Pipe')]
        raise OSError('unreadable bad versions')

    account.publish_of_app = AsyncMock(side_effect=publish_of_app)
    account.deployments_versions = AsyncMock(side_effect=deployments_versions)
    monkeypatch.setattr(account_pkg, 'account', account)

    tiles = await pipe_deploy_mod.desktop_pipe_tiles(account, _caller(), names)
    assert [t['id'] for t in tiles] == ['acme.good']
    assert tiles[0]['onDesktop'] is True
    assert bad_publish_reads == [('org-1', 'pipe', 'acme.bad')]

    # Also isolate per-item failures when the version-entries batch fails
    account2 = _catalog_account(
        own_rows=[_pub('acme.good', ME, version=2), _pub('acme.bad', ME, version=1)],
        public_rows=[],
        versions={('org-1', 'acme.good'): [_listed(2, name='Good Pipe')]},
    )
    account2.deployments_kinds = AsyncMock(return_value={'acme.good': 'pipe', 'acme.bad': 'pipe'})

    async def flaky_version_entries(wanted):
        if len(wanted) > 1 or wanted[0][1] == 'acme.bad':
            raise OSError('bad version entry')
        return {('org-1', 'acme.good', 2): _listed(2, name='Good Pipe')}

    account2.deployments_version_entries = AsyncMock(side_effect=flaky_version_entries)
    tiles2 = await pipe_deploy_mod.desktop_pipe_tiles(account2, _caller(), names)
    assert [t['id'] for t in tiles2] == ['acme.good']


# ==== Who published it, by name ==================================================

#: How each publishing organization is named on record; org-7 has no name.
ORG_NAMES = {'org-1': 'Acme Inc', 'org-9': 'Zeta Labs'}


def _named(account):
    """``account`` answering each organization's display name from :data:`ORG_NAMES`, recording what was asked."""
    asked = []

    async def org_names(org_ids):
        asked.append(sorted(org_ids))
        return {org: ORG_NAMES[org] for org in org_ids if org in ORG_NAMES}

    account.org_names = AsyncMock(side_effect=org_names)
    return asked


def _publishers(entries):
    """Each entry's ``(id, publisher, publisherName)``; the name None when the entry carries none."""
    return [(e['id'], e['publisher'], e.get('publisherName')) for e in entries]


@pytest.mark.asyncio
async def test_the_catalog_names_each_agents_publisher_by_its_organizations_name():
    """The Catalog shows who published an agent by name, beside its developer id; its entries' names in one read."""
    account = _catalog_account(
        own_rows=[_pub('acme.mine', ME, version=3)],
        public_rows=[
            _pub('zeta.storePipe', PUBLIC, org='org-9', version=5, artifact_state='ready'),
            _pub('omega.unnamed', PUBLIC, org='org-7', version=1, artifact_state='ready'),
        ],
        versions={
            ('org-1', 'acme.mine'): [_listed(3, name='Mine')],
            ('org-9', 'zeta.storePipe'): [_listed(5, name='Store pipe')],
            ('org-7', 'omega.unnamed'): [_listed(1, name='Unnamed')],
        },
    )
    asked = _named(account)

    entries = await pipe_deploy_mod.catalog_pipe_entries(account, _caller())

    assert _publishers(entries) == [
        ('acme.mine', 'acme', 'Acme Inc'),
        ('omega.unnamed', 'omega', None),
        ('zeta.storePipe', 'zeta', 'Zeta Labs'),
    ]
    assert 'publisherName' not in entries[1]
    # The own rungs' walk names its own picks first; the Catalog's entries are named in one read
    assert asked[-1] == ['org-1', 'org-7', 'org-9']


@pytest.mark.asyncio
async def test_the_pickers_and_an_agents_detail_name_its_publisher_by_its_organizations_name(monkeypatch):
    """The picker of own publications, the store search, and one agent's entry (its detail and desktop tile)."""
    account = AsyncMock()
    account.publish_list = AsyncMock(
        return_value=[
            _pub('acme.mine', ME, version=7),
            _pub('zeta.docBrain', PUBLIC, org='org-9', artifact_state='ready', snapshot={'name': 'Doc Brain'}),
        ]
    )
    _named(account)

    own = await pipe_deploy_mod.own_pipe_publications(account, _caller())
    found = await pipe_deploy_mod.search_public_pipes(account, _caller(), 'doc')

    assert _publishers(own) == [('acme.mine', 'acme', 'Acme Inc')]
    assert _publishers(found) == [('zeta.docBrain', 'zeta', 'Zeta Labs')]

    monkeypatch.setattr(
        pipe_deploy_mod,
        'resolve_pins',
        AsyncMock(return_value=SimpleNamespace(first=_pin(org='org-9', name='zeta.supportBot', version=6))),
    )
    account.deployments_versions = AsyncMock(return_value=[_listed(6, name='Six')])
    entry = await pipe_deploy_mod.reachable_pipe_entry(account, _caller(), 'zeta.supportBot')
    assert (entry['publisher'], entry.get('publisherName')) == ('zeta', 'Zeta Labs')


@pytest.mark.asyncio
async def test_desktop_tiles_and_removed_entries_name_their_publisher_by_its_organizations_name():
    """The batched desktop path names each tile's publisher, in one read, as the Catalog and one agent's entry do."""
    account = _catalog_account(
        own_rows=[_pub('acme.mine', ME, version=3)],
        public_rows=[
            _pub('zeta.storePipe', PUBLIC, org='org-9', version=5, artifact_state='ready'),
            _pub('omega.unnamed', PUBLIC, org='org-7', version=1, artifact_state='ready'),
        ],
        versions={
            ('org-1', 'acme.mine'): [_listed(3, name='Mine')],
            ('org-9', 'zeta.storePipe'): [_listed(5, name='Store pipe')],
            ('org-7', 'omega.unnamed'): [_listed(1, name='Unnamed')],
        },
    )
    names = ['zeta.storePipe', 'acme.mine', 'omega.unnamed']
    account.deployments_kinds = AsyncMock(return_value={n: 'pipe' for n in names})
    asked = _named(account)

    tiles = await pipe_deploy_mod.desktop_pipe_tiles(account, _caller(), names)
    removed = await pipe_deploy_mod.removed_pipe_entries(account, _caller(), names)

    expected = [
        ('zeta.storePipe', 'zeta', 'Zeta Labs'),
        ('acme.mine', 'acme', 'Acme Inc'),
        ('omega.unnamed', 'omega', None),
    ]
    assert _publishers(tiles) == expected
    assert _publishers(removed) == expected
    assert all(t['onDesktop'] for t in tiles) and not any(r['onDesktop'] for r in removed)
    # One read of the names per desktop, never one per tile
    assert asked == [['org-1', 'org-7', 'org-9'], ['org-1', 'org-7', 'org-9']]
    account.publish_list.assert_awaited()
    account.deployments_versions.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_publishers_name_that_cannot_be_read_leaves_the_entries_listed_by_their_developer_id():
    account = AsyncMock()
    account.publish_list = AsyncMock(return_value=[_pub('acme.mine', ME, version=7)])
    account.org_names = AsyncMock(side_effect=RuntimeError('the organizations table is down'))

    entries = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert _publishers(entries) == [('acme.mine', 'acme', None)]
