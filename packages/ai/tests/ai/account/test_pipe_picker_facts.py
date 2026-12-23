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

"""A person's own publications and the store search show what the version served NOW says of itself."""

import pytest

from ai.account import pipe_deploy as pipe_deploy_mod

from .test_pipe_deploy import ME, PUBLIC, TEAM_A, TEAM_B, _caller, _catalog_account, _listed, _pub

OLD = {'name': 'Old name', 'description': 'old words', 'tagline': 'old tag', 'icon': 'o.png', 'readme': 'O.md'}


def _entry(version, name, **manifest):
    """A registry entry of a version with a store block."""
    return {**_listed(version, name=name, **manifest), 'pipelineName': f'pipeline {name}'}


@pytest.mark.asyncio
async def test_an_entry_shows_the_facts_of_the_version_served_now():
    """The row keeps the facts of the first deploy to the rung; the version it serves has its own."""
    account = _catalog_account(
        own_rows=[_pub('acme.bot', ME, version=2, snapshot=OLD)],
        public_rows=[],
        versions={
            ('org-1', 'acme.bot'): [
                _entry(1, 'Old name', description='old words'),
                _entry(2, 'New name', description='new words', tagline='new tag', icon='n.png', readme='N.md'),
            ]
        },
    )

    (entry,) = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert (entry['name'], entry['description'], entry['tagline']) == ('New name', 'new words', 'new tag')
    assert entry['icon'].endswith('n.png') and entry['readme'].endswith('N.md') and '/v2/' in entry['icon']
    account.deployments_version_entries.assert_awaited_once_with([('org-1', 'acme.bot', 2)])
    account.publish_list.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_row_that_names_no_org_is_read_in_the_callers():
    row = _pub('acme.bot', ME, version=2, snapshot=OLD)
    row['orgId'] = None
    versions = {('org-1', 'acme.bot'): [_entry(2, 'New name')]}
    account = _catalog_account(own_rows=[row], public_rows=[], versions=versions)

    (entry,) = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert entry['name'] == 'New name'


@pytest.mark.asyncio
async def test_a_fact_only_the_older_version_had_is_not_shown():
    account = _catalog_account(
        own_rows=[_pub('acme.bot', ME, version=2, snapshot=OLD)],
        public_rows=[],
        versions={('org-1', 'acme.bot'): [_entry(2, 'New name', tagline='new tag')]},
    )

    (entry,) = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    # With no description the tagline stands in its place
    assert entry['description'] == 'new tag' and 'icon' not in entry and 'readme' not in entry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('version', 'name'),
    [
        ({'version': 2, 'pipelineName': 'Its pipeline'}, 'Its pipeline'),
        ({'version': 2, 'pipelineName': 'Its pipeline', 'metadata': {'manifest': {'name': ''}}}, 'Its pipeline'),
        ({'version': 2, 'metadata': None}, 'acme.bot'),
        ({'version': 2, 'metadata': {'manifest': 'text'}}, 'acme.bot'),
    ],
)
async def test_a_version_with_no_store_information_shows_its_pipeline_name_else_the_registrys(version, name):
    account = _catalog_account(
        own_rows=[_pub('acme.bot', ME, version=2, snapshot=OLD)],
        public_rows=[],
        versions={('org-1', 'acme.bot'): [version]},
    )

    (entry,) = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert entry['name'] == name


@pytest.mark.asyncio
async def test_a_registry_that_cannot_be_read_or_lacks_the_version_leaves_the_stored_facts():
    """No entry is dropped for it, in the list or in the search."""
    rows = [_pub('acme.bot', ME, version=2, snapshot=OLD)]
    store = [_pub('zeta.bot', PUBLIC, org='org-9', artifact_state='ready', snapshot=OLD)]
    for versions in ({}, {('org-1', 'acme.bot'): RuntimeError('down'), ('org-9', 'zeta.bot'): RuntimeError('down')}):
        account = _catalog_account(own_rows=rows, public_rows=store, versions=versions)
        (entry,) = await pipe_deploy_mod.own_pipe_publications(account, _caller())
        assert (entry['name'], entry['description']) == ('Old name', 'old words')
        (entry,) = await pipe_deploy_mod.search_public_pipes(account, _caller(), 'old words')
        assert entry['name'] == 'Old name'


@pytest.mark.asyncio
async def test_the_store_search_matches_the_words_of_the_version_served_now_only():
    account = _catalog_account(
        own_rows=[],
        public_rows=[_pub('zeta.bot', PUBLIC, org='org-9', version=2, artifact_state='ready', snapshot=OLD)],
        versions={
            ('org-9', 'zeta.bot'): [_entry(1, 'Old name'), _entry(2, 'Fresh', description='new words', tagline='tag2')]
        },
    )

    async def found(term):
        return [entry['name'] for entry in await pipe_deploy_mod.search_public_pipes(account, _caller(), term)]

    for term in ('zeta.bot', 'fresh', 'NEW WORDS', 'tag2'):
        assert await found(term) == ['Fresh'], term
    for term in ('old name', 'old words', 'old tag'):
        assert await found(term) == [], term


@pytest.mark.asyncio
async def test_each_group_is_ordered_by_the_names_shown_and_the_registry_read_once():
    """Places keep their order; a pipe is listed once, at the rung that answers the caller."""
    account = _catalog_account(
        own_rows=[
            _pub('acme.a', ME, snapshot={'name': 'a'}),
            _pub('acme.b', ME, snapshot={'name': 'b'}),
            _pub('acme.c', TEAM_A, snapshot={'name': 'c'}),
            _pub('acme.a', TEAM_B, version=5, snapshot={'name': 'a'}),
        ],
        public_rows=[],
        versions={
            ('org-1', 'acme.a'): [_entry(1, 'Zed')],
            ('org-1', 'acme.b'): [_entry(1, 'Yak')],
            ('org-1', 'acme.c'): [_entry(1, 'Ant')],
        },
    )

    entries = await pipe_deploy_mod.own_pipe_publications(account, _caller())

    assert [
        (entry['name'], entry['rung'], entry['teamName'] if entry['rung'] == 'team' else '') for entry in entries
    ] == [
        ('Yak', 'me', ''),
        ('Zed', 'me', ''),
        ('Ant', 'team', 'TEAM A'),
    ]
    account.deployments_version_entries.assert_awaited_once()


@pytest.mark.asyncio
async def test_nothing_published_reads_no_registry():
    account = _catalog_account(own_rows=[], public_rows=[], versions={})
    assert await pipe_deploy_mod.own_pipe_publications(account, _caller()) == []
    assert await pipe_deploy_mod.search_public_pipes(account, _caller(), 'x') == []
    account.deployments_version_entries.assert_not_awaited()
