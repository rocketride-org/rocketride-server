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

"""Contract tests for the deployments interface (file backend / OSS default).

These tests define the BEHAVIORAL CONTRACT of the teams-as-environments
model — publish immutability, pointer-move deploys, honest rollback labels,
soft removal, denormalized audit identity, sha256 artifact locking — over a
real filesystem store. The SaaS DB implementation must satisfy the same
assertions (its suite reuses these semantics against the DB).
"""

import asyncio
import json
import os
import shutil
import tempfile
import time

import pytest

import ai.account.deployment_backend as deployment_backend
from ai.account.deployment_backend import (
    BuildWriteRefused,
    FileDeploymentBackend,
    artifact_content_dir,
    artifact_path,
    audience_display,
    audience_handle,
    build_fingerprint,
    delete_block_of,
)
from ai.account.store import StorageError, StorageNotFoundError
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory.memory import MemoryStore


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def store():
    """A throwaway filesystem IStore."""
    temp_path = tempfile.mkdtemp()
    yield FilesystemStore(f'filesystem://{temp_path}')
    shutil.rmtree(temp_path, ignore_errors=True)


@pytest.fixture
def backend(store):
    """The file deployment backend over the throwaway store."""
    return FileDeploymentBackend(store)


ACTOR = {'userId': 'user-1', 'display': 'Rod C', 'email': 'rod@example.com'}
OTHER = {'userId': 'user-2', 'display': 'M Harris', 'email': 'mh@example.com'}
#: A webhook source as the canvas writes one
WEBHOOK = {
    'id': 'webhook_1',
    'provider': 'rocketride.webhook',
    'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
}
PIPE = {'schema': 2, 'project_id': 'proj-1', 'name': 'Invoice Ingest', 'source': 'webhook_1', 'components': [WEBHOOK]}


# ============================================================================
# Publish — immutable registry
# ============================================================================


class TestVersionEntries:
    @pytest.mark.asyncio
    async def test_many_versions_of_many_projects_in_one_call(self, backend):
        """R16: each asked version's entry; one the registry does not hold, or a project with no meta, is absent."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR, 'first')
        await backend.publish('org-1', 'acme.proj-1', {**PIPE, 'name': 'v2'}, ACTOR, 'second')
        await backend.publish('org-2', 'zeta.other', {**PIPE, 'project_id': 'other'}, ACTOR, 'theirs')

        found = await backend.version_entries(
            [
                ('org-1', 'acme.proj-1', 1),
                ('org-1', 'acme.proj-1', 2),
                ('org-1', 'acme.proj-1', 9),
                ('org-2', 'zeta.other', 1),
                ('org-2', 'zeta.never', 1),
            ]
        )

        assert sorted(found) == [('org-1', 'acme.proj-1', 1), ('org-1', 'acme.proj-1', 2), ('org-2', 'zeta.other', 1)]
        assert found[('org-1', 'acme.proj-1', 2)]['comment'] == 'second'

    @pytest.mark.asyncio
    async def test_each_projects_meta_is_read_once(self, backend, monkeypatch):
        """Three versions of one project cost one meta read."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR, 'first')
        reads = []
        read_meta = backend._read_meta

        async def counted(org_id, project_id):
            reads.append((org_id, project_id))
            return await read_meta(org_id, project_id)

        monkeypatch.setattr(backend, '_read_meta', counted)
        await backend.version_entries(
            [('org-1', 'acme.proj-1', 1), ('org-1', 'acme.proj-1', 2), ('org-1', 'acme.proj-1', 3)]
        )
        assert reads == [('org-1', 'acme.proj-1')]


#: One pipeline file as the server stored it before whole numbers had one spelling: deployed with the Python client
#: (``x`` is 1.0, ``y`` is -0.0) and with the TypeScript one (1 and 0). Recorded from a running server.
RECORDED = """{
 "components": [
  {
   "config": {
    "mode": "Source",
    "type": "rocketride.webhook"
   },
   "id": "w",
   "provider": "rocketride.webhook"
  },
  {
   "config": {
    "laneName": "text"
   },
   "id": "r",
   "input": [
    {
     "from": "w",
     "lane": "text"
    }
   ],
   "provider": "rocketride.response_text"
  }
 ],
 "name": "N",
 "project_id": "n220d893c",
 "schema": 2,
 "source": "w",
 "store": {},
 "viewport": {
  "x": %s,
  "y": %s,
  "zoom": 1.5
 },
 "z": 0
}"""
RECORDED_VERSIONS = [
    (RECORDED % ('1.0', '-0.0'), 489, 'f82bb28aeba2f4acc14ce6b577919dbdbfdc5144ee96e939b02a6fdf770dfaa4'),
    (RECORDED % ('1', '0'), 484, '8277c8e7775c4b82a45f309fa1311b37b20d02467e801820ade0317f9076feb7'),
]


class TestRecordedVersions:
    """Versions published before whole numbers had one spelling keep their file, size and fingerprint."""

    @pytest.mark.asyncio
    async def test_a_recorded_version_loads_as_it_was_stored(self, backend, store):
        name, folder = 'acme.n220d893c', 'orgs/org-1/files/.deployments/acme.n220d893c'
        entries = []
        for number, (text, size, sha) in enumerate(RECORDED_VERSIONS, 1):
            path = f'{folder}/v{number:06d}-{sha[:8]}.json'
            await store.write_file(path, text)
            entries.append({'version': number, 'sha256': sha, 'bytes': size, 'kind': 'pipe', 'artifactPath': path})
        meta = {'projectId': name, 'orgId': 'org-1', 'versions': entries, 'publishes': {}, 'history': []}
        await store.write_file(f'{folder}/meta.json', json.dumps(meta))

        for number, (text, _size, _sha) in enumerate(RECORDED_VERSIONS, 1):
            loaded = await backend.artifact('org-1', name, number)
            assert json.dumps(loaded, sort_keys=True, indent=1) == text, (
                'handed out with the numbers it was stored with'
            )
            assert await store.read_file(entries[number - 1]['artifactPath']) == text

    @pytest.mark.asyncio
    async def test_the_fingerprint_rule_gives_the_recorded_fingerprints(self, backend):
        for text, size, sha in RECORDED_VERSIONS:
            entry = await backend.publish('org-1', 'acme.n220d893c', json.loads(text), ACTOR)
            assert (entry['bytes'], entry['sha256']) == (size, sha)


class TestPublish:
    @pytest.mark.asyncio
    async def test_versions_are_monotonic_and_immutable(self, backend, store):
        v1 = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR, 'first')
        v2 = await backend.publish('org-1', 'acme.proj-1', {**PIPE, 'name': 'v2'}, ACTOR, 'second')
        assert (v1['version'], v2['version']) == (1, 2)

        # Both artifacts exist independently — publishing never overwrites.
        # Read via the entries' STORED paths: that is the reader contract.
        assert await store.read_file(v1['artifactPath'])
        assert await store.read_file(v2['artifactPath'])

        # Registry keeps both entries, newest first via versions().
        versions = await backend.versions('org-1', 'acme.proj-1')
        assert [v['version'] for v in versions] == [2, 1]

    @pytest.mark.asyncio
    async def test_registry_entry_carries_denormalized_audit_identity(self, backend):
        entry = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR, 'note')
        # WHO published survives even if the user row is later deleted.
        assert entry['publishedBy'] == ACTOR
        assert entry['comment'] == 'note'
        assert entry['sha256'] and entry['bytes'] > 0
        assert entry['pipelineName'] == 'Invoice Ingest'

    @pytest.mark.asyncio
    async def test_publish_stamps_kind_state_and_metadata(self, backend):
        """The rail contract: kind rides the artifact dict, state is stamped by kind."""
        pipe = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        assert (pipe['kind'], pipe['state']) == ('pipe', 'private')
        # Display name always lives in metadata.manifest (pipelineName is legacy)
        assert pipe['metadata']['manifest']['name'] == 'Invoice Ingest'

        # App artifacts carry kind:'app' and deploy 'private' (internal-eligible;
        # the developer submits for review separately)
        app_artifact = {'kind': 'app', 'appId': 'acme.brandy', 'name': 'Brandy', 'appVersion': '1.0.0'}
        app = await backend.publish('org-1', 'acme.brandy', app_artifact, ACTOR)
        assert (app['kind'], app['state']) == ('app', 'private')
        assert app['metadata']['manifest']['name'] == 'Brandy'

    @pytest.mark.asyncio
    async def test_publish_persists_caller_metadata(self, backend):
        """A caller-supplied metadata blob is stored; manifest.name is synthesized when absent."""
        metadata = {'manifest': {'id': 'acme.brandy', 'categories': ['tools']}, 'build': {'errors': []}}
        entry = await backend.publish(
            'org-1', 'acme.brandy', {'kind': 'app', 'name': 'Brandy'}, ACTOR, metadata=metadata
        )
        assert entry['metadata']['build'] == {'errors': []}
        assert entry['metadata']['manifest']['categories'] == ['tools']
        # The synthesized display name fills the gap the caller left
        assert entry['metadata']['manifest']['name'] == 'Brandy'

    @pytest.mark.asyncio
    async def test_pre_rail_entries_read_without_new_keys(self, backend, store):
        """Old meta.json entries (no kind/state/metadata) still list and load."""
        entry = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        # Strip the rail keys in place — simulating a pre-0012 meta.json
        meta_path = 'orgs/org-1/files/.deployments/acme.proj-1/meta.json'
        import json as _json

        meta = _json.loads(await store.read_file(meta_path))
        for key in ('kind', 'state', 'metadata'):
            meta['versions'][0].pop(key, None)
        await store.write_file(meta_path, _json.dumps(meta))

        versions = await backend.versions('org-1', 'acme.proj-1')
        assert versions[0]['version'] == entry['version']
        assert 'kind' not in versions[0]  # readers tolerate absence via .get()
        artifact = await backend.artifact('org-1', 'acme.proj-1', entry['version'])
        assert artifact['name'] == 'Invoice Ingest'

    @pytest.mark.asyncio
    async def test_publish_requires_actor_and_pipeline(self, backend):
        with pytest.raises(ValueError, match='actor.userId'):
            await backend.publish('org-1', 'acme.proj-1', PIPE, {})
        with pytest.raises(ValueError, match='pipeline'):
            await backend.publish('org-1', 'acme.proj-1', {}, ACTOR)

    @pytest.mark.asyncio
    async def test_ids_must_be_path_safe(self, backend):
        for bad in ('a/b', '..', '.', '@x', '=x', ''):
            with pytest.raises(ValueError):
                await backend.publish('org-1', bad, PIPE, ACTOR)
            with pytest.raises(ValueError):
                await backend.publish(bad, 'acme.proj-1', PIPE, ACTOR)

    @pytest.mark.asyncio
    async def test_a_pipe_without_its_format_marker_is_refused(self, backend):
        """A pipe with no root ``schema: 2`` is refused with the format sentence, and no version is stored."""
        # Deferred, as the backend's own import is: the task package's init pulls the task server
        from ai.modules.task.pipeline import FORMAT_MARKER_MISSING

        unmarked = {key: value for key, value in PIPE.items() if key != 'schema'}

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', unmarked, ACTOR)

        assert str(refused.value) == FORMAT_MARKER_MISSING
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_pipe_holding_dollar_brace_text_is_published_as_written(self, backend):
        """A ``${...}`` in a setting is text: the publish takes it, and the stored version holds it unchanged."""
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'source': 'webhook_1',
            'components': [
                {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}},
                {
                    'id': 'prompt_1',
                    'provider': 'rocketride.prompt',
                    'config': {'instructions': ['${ROCKETRIDE_X}']},
                    'input': [{'lane': 'questions', 'from': 'webhook_1'}],
                },
            ],
        }

        try:
            entry = await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)
        except ValueError as refused:
            pytest.fail(f'the publish was refused: {refused}')

        artifact = await backend.artifact('org-1', 'acme.proj-1', entry['version'])
        assert artifact['components'][1]['config'] == {'instructions': ['${ROCKETRIDE_X}']}

    @pytest.mark.asyncio
    async def test_a_component_with_no_config_is_published_as_a_start_takes_it(self, backend):
        """A start gives a component with no config an empty one, so publish takes it too, and stores it as sent."""
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'components': [{'id': 'chat_1', 'provider': 'rocketride.chat'}],
        }

        entry = await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        artifact = await backend.artifact('org-1', 'acme.proj-1', entry['version'])
        assert artifact['components'] == [{'id': 'chat_1', 'provider': 'rocketride.chat'}]

    @pytest.mark.asyncio
    async def test_a_setting_without_the_form_its_node_declares_is_refused_at_publish(self, backend):
        """An old scope value on a database node: the resolver's pattern check refuses it, in the leaf's own words."""
        from ai.common.node_config import node_schema

        if node_schema('rocketride.rocketride_vector') is None:
            pytest.skip('rocketride_vector service definition is not loaded')
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'components': [{'id': 'vec_1', 'provider': 'rocketride.rocketride_vector', 'config': {'scope': 'org'}}],
        }

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert 'rocketride_vector: ' in str(refused.value)
        assert (
            '"scope" must be @org (the default), @team, @me, @<team name> or =team/<team id>; an empty scope is read as @org'
            in str(refused.value)
        )
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_reserved_value_any_source_reaches_is_refused_at_publish(self, backend):
        """A published pipe is entered by any of its sources: a reserved value on a node one of them reaches is refused."""
        from ai.common.node_config import node_schema
        from ai.modules.task.engine_key import pipeline_stack

        if node_schema('rocketride.response_text') is None or pipeline_stack({'components': []}, '') is None:
            pytest.skip('the engine (its schemas and its walk) is not loaded')
        hook = {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'}
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'components': [
                {'id': 'hook1', 'provider': 'rocketride.webhook', 'config': dict(hook)},
                {'id': 'hook2', 'provider': 'rocketride.webhook', 'config': dict(hook)},
                {
                    'id': 'r1',
                    'provider': 'rocketride.response_text',
                    'config': {'laneName': 'my_text'},
                    'input': [{'lane': 'text', 'from': 'hook1'}],
                },
                {
                    'id': 'r2',
                    'provider': 'rocketride.response_text',
                    'config': {'laneName': 'metadata'},
                    'input': [{'lane': 'text', 'from': 'hook2'}],
                },
            ],
        }

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert "Result key 'metadata' is reserved" in str(refused.value)
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_config_its_node_refuses_is_refused_at_publish_by_the_check_a_start_makes(self, backend):
        """Publish runs the start's component check on real nodes: a setting the node does not declare is refused."""
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            # old shape on purpose: the refusal of a key the node does not declare
            'components': [{'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {'notASetting': 1}}],
        }

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert str(refused.value).startswith('rocketride.chat: ') and 'unknown config key "notASetting"' in str(
            refused.value
        )
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_pipe_no_start_can_enter_is_refused(self, backend):
        """No top-level source, no component marked a source and no source node: no address can start it."""
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'components': [
                {'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': {'instructions': ['Answer.']}}
            ],
        }

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert str(refused.value).startswith('Pipeline has no source component')
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_chain_deeper_than_the_engine_calls_is_refused(self, backend):
        """A component a source's data reaches through more nested lane calls than the engine allows is refused."""
        refused_pipe = _chain(MAX_BIND_DEPTH + 1)

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', refused_pipe, ACTOR)

        assert f'prompt_{MAX_BIND_DEPTH + 1}' in str(refused.value)
        assert f'{MAX_BIND_DEPTH} nested lane calls' in str(refused.value)
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_chain_as_deep_as_the_engine_calls_is_published(self, backend):
        """The last component the engine still calls may sit exactly at its limit."""
        entry = await backend.publish('org-1', 'acme.proj-1', _chain(MAX_BIND_DEPTH), ACTOR)

        assert entry['version'] == 1

    @pytest.mark.asyncio
    async def test_a_chain_from_a_source_node_nothing_marks_is_refused(self, backend):
        """
        A pipe entered only by naming its source node (no ``source``, no ``mode: Source``) is measured from it.
        """
        pipe = _chain(70)
        del pipe['source']
        pipe['components'][0] = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert f'prompt_{MAX_BIND_DEPTH + 1}' in str(refused.value)
        assert 'the data of source webhook_1' in str(refused.value)
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    async def test_a_wiring_fault_does_not_refuse_a_pipe_that_starts(self, backend):
        """
        The engine's wiring pass names a lane its node does not take, and never stops a run on it: publish takes it.
        """
        pipe = _chain(1)
        pipe['components'][1]['input'] = [{'lane': 'image', 'from': 'webhook_1'}]

        entry = await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert entry['version'] == 1

    @pytest.mark.asyncio
    async def test_duplicate_component_ids_are_refused_in_the_engines_words(self, backend):
        """Two components with one id: the engine's validate refuses it, and so does publish, in the same sentence."""
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'source': 'webhook_1',
            'components': [WEBHOOK, {**WEBHOOK, 'config': dict(WEBHOOK['config'])}],
        }

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert 'Duplicate component webhook_1' in str(refused.value)
        assert await backend.versions('org-1', 'acme.proj-1') == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'number', [float('nan'), float('inf'), float('-inf')], ids=['NaN', 'Infinity', '-Infinity']
    )
    async def test_a_number_json_cannot_hold_is_refused(self, backend, number):
        """NaN and the infinities are no JSON: the artifact would be text no JSON reader takes, so publish refuses it."""
        pipe = {
            'schema': 2,
            'project_id': 'proj-1',
            'name': 'n',
            'source': 'webhook_1',
            'components': [WEBHOOK],
            'viewport': {'x': 0, 'y': 0, 'zoom': number},
        }

        with pytest.raises(ValueError) as refused:
            await backend.publish('org-1', 'acme.proj-1', pipe, ACTOR)

        assert 'pipeline: viewport.zoom' in str(refused.value)
        assert await backend.versions('org-1', 'acme.proj-1') == []


#: The engine's limit on nested lane calls: CONST_MAX_BIND_DEPTH in engine-lib/engLib/store/filters/pipe/pipe.hpp
MAX_BIND_DEPTH = 64


def _chain(length):
    """A webhook source feeding ``length`` prompts one after another, each on the questions lane of the one before."""
    components = [WEBHOOK]
    for index in range(1, length + 1):
        upstream = components[-1]['id']
        components.append(
            {
                'id': f'prompt_{index}',
                'provider': 'rocketride.prompt',
                'config': {'instructions': ['Answer.']},
                'input': [{'lane': 'questions', 'from': upstream}],
            }
        )
    return {'schema': 2, 'project_id': 'proj-1', 'name': 'n', 'source': 'webhook_1', 'components': components}


# ============================================================================
# Publishes — audience pointers (user | team | public)
# ============================================================================

AUD_USER = {'type': 'user', 'id': 'user-1'}
AUD_TEAM = {'type': 'team', 'id': 'team-1'}
AUD_PUBLIC = {'type': 'public', 'id': ''}
APP = {'kind': 'app', 'appId': 'acme.brandy', 'name': 'Brandy', 'appVersion': '1.0.0'}


class TestPublishes:
    @pytest.mark.asyncio
    async def test_publish_set_upserts_one_binding_per_audience(self, backend):
        """publish_set creates the audience binding (born 'enabled') and
        repoints it in place; artifactState joins the deployment's review state.
        """
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)  # 'private'
        v2 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR, comment='swapped the icon')

        row = await backend.publish_set(
            'org-1', 'app', 'acme.brandy', AUD_TEAM, v1['version'], {'name': 'Brandy', 'mode': 'free'}, ACTOR
        )
        assert (row['audience'], row['state'], row['version']) == (AUD_TEAM, 'enabled', 1)
        assert row['artifactState'] == 'private'  # the bound deployment's review state
        assert row['snapshot']['name'] == 'Brandy'

        # Repoint the SAME audience — still exactly one binding for it
        row = await backend.publish_set(
            'org-1', 'app', 'acme.brandy', AUD_TEAM, v2['version'], {'name': 'Brandy v2'}, ACTOR
        )
        assert row['version'] == 2
        rows = await backend.publish_of_app('org-1', 'app', 'acme.brandy')
        assert len(rows) == 1 and rows[0]['snapshot']['name'] == 'Brandy v2'

        # History rows are self-describing: the audience pair rides with its
        # display name ('' when the caller passed a bare dict) and never a
        # handle (composed per reader when the row is read), and a repoint
        # records the version it moved OFF of.
        binds = [
            r
            for r in (await backend.history('org-1', 'acme.brandy'))['rows']
            if r['action'] == 'publish' and (r.get('data') or {}).get('audience')
        ]
        assert [b['data']['audience'] for b in binds] == [{'type': 'team', 'id': 'team-1', 'name': ''}] * 2
        assert binds[0]['data']['previousVersion'] == 1  # newest first: the repoint
        assert 'previousVersion' not in binds[1]['data']  # the first bind moved off nothing

        # The DEPLOY rows (no audience) ride the developer's comment when
        # one was given, and stay bare when not.
        deploys = [
            r
            for r in (await backend.history('org-1', 'acme.brandy'))['rows']
            if r['action'] == 'publish' and not (r.get('data') or {}).get('audience')
        ]
        assert deploys[0]['data'] == {'comment': 'swapped the icon'}  # newest first: v2
        assert not (deploys[1].get('data') or {})  # v1 had no comment

    @pytest.mark.asyncio
    async def test_publish_set_lands_the_binding_in_the_requested_state(self, backend):
        """A caller carrying a disabled state through a version bump lands it in
        the same write; a repoint without one re-enables; anything else is refused.
        """
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        v2 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        row = await backend.publish_set(
            'org-1', 'app', 'acme.brandy', AUD_TEAM, v1['version'], {'name': 'B'}, ACTOR, state='disabled'
        )
        assert (row['state'], row['version']) == ('disabled', 1)
        rows = await backend.publish_of_app('org-1', 'app', 'acme.brandy')
        assert [(r['state'], r['version']) for r in rows] == [('disabled', 1)]

        row = await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_TEAM, v2['version'], {'name': 'B'}, ACTOR)
        assert (row['state'], row['version']) == ('enabled', 2)

        with pytest.raises(ValueError):
            await backend.publish_set(
                'org-1', 'app', 'acme.brandy', AUD_TEAM, v2['version'], {'name': 'B'}, ACTOR, state='removed'
            )

    @pytest.mark.asyncio
    async def test_publish_set_requires_a_registry_version(self, backend):
        """Publishing a version the rail has never seen is refused."""
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        with pytest.raises(StorageError):
            await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_TEAM, 99, {}, ACTOR)

    @pytest.mark.asyncio
    async def test_publish_lifecycle_get_list_and_binding_state(self, backend):
        """get/list see live bindings; binding-state flips disable/remove."""
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_USER, v1['version'], {'name': 'B'}, ACTOR)
        await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_PUBLIC, v1['version'], {'name': 'B'}, ACTOR)

        # Bindings are born 'enabled'; the deployment's review state rides as artifactState
        got = await backend.publish_get('org-1', 'app', 'acme.brandy', AUD_USER)
        assert (got['state'], got['artifactState']) == ('enabled', 'private')
        rows = await backend.publish_list('org-1', 'app', [AUD_USER, AUD_PUBLIC, AUD_TEAM])
        assert {(r['audience']['type'], r['state']) for r in rows} == {('user', 'enabled'), ('public', 'enabled')}

        # disable pulls the binding; soft-remove hides it from every reader
        flipped = await backend.publish_set_state('org-1', 'app', 'acme.brandy', AUD_PUBLIC, 'disabled', ACTOR)
        assert flipped['state'] == 'disabled'
        await backend.publish_set_state('org-1', 'app', 'acme.brandy', AUD_USER, 'removed', ACTOR)
        assert await backend.publish_get('org-1', 'app', 'acme.brandy', AUD_USER) is None
        with pytest.raises(ValueError):
            await backend.publish_set_state('org-1', 'app', 'acme.brandy', AUD_PUBLIC, 'ready', ACTOR)

        # Unbind rows say WHICH rung was touched — "v1 removed" alone would
        # read as the version vanishing from the registry.
        by_action = {r['action']: r for r in (await backend.history('org-1', 'acme.brandy'))['rows']}
        assert by_action['disabled']['data']['audience'] == {'type': 'public', 'id': '', 'name': ''}
        assert by_action['removed']['data']['audience'] == {'type': 'user', 'id': 'user-1', 'name': ''}

    @pytest.mark.asyncio
    async def test_publish_list_of_the_public_audience_returns_public_rows_only(self, backend):
        """Team and user pins never reach a public-rung listing (app_rows.public_winners relies on it)."""
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        for audience in (AUD_USER, AUD_TEAM, AUD_PUBLIC):
            await backend.publish_set('org-1', 'app', 'acme.brandy', audience, v1['version'], {'name': 'B'}, ACTOR)
        rows = await backend.publish_list('org-1', 'app', [AUD_PUBLIC])
        assert [r['audience'] for r in rows] == [AUD_PUBLIC]

    @pytest.mark.asyncio
    async def test_set_artifact_state_review_lifecycle(self, backend):
        """The review lifecycle lives on the deployment: private -> submit ->
        ready | rejected, with illegal transitions refused and a history event
        per move. The seeder may also override the born state directly.
        """
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)  # 'private'
        assert v1['state'] == 'private'

        submitted = await backend.set_artifact_state('org-1', 'acme.brandy', 1, 'submit', ACTOR)
        assert submitted['state'] == 'submit'
        approved = await backend.set_artifact_state('org-1', 'acme.brandy', 1, 'ready', ACTOR)
        assert approved['state'] == 'ready'

        # ready -> submit is not a legal move
        with pytest.raises(ValueError):
            await backend.set_artifact_state('org-1', 'acme.brandy', 1, 'submit', ACTOR)

        # The seeder can register a pre-approved artifact directly
        seeded = await backend.publish('org-1', 'acme.brandy', APP, ACTOR, state='ready')
        assert seeded['state'] == 'ready'
        with pytest.raises(ValueError):
            await backend.publish('org-1', 'acme.brandy', APP, ACTOR, state='enabled')

        # The review events land on the one history stream (newest first),
        # each carrying both endpoints of its transition.
        envelope = await backend.history('org-1', 'acme.brandy')
        review = {r['action']: r for r in envelope['rows'] if r['action'] in ('request', 'approved', 'rejected')}
        assert list(review) == ['approved', 'request']
        assert review['request']['data'] == {'from': 'private', 'to': 'submit'}
        assert review['approved']['data'] == {'from': 'submit', 'to': 'ready'}


# ============================================================================
# Deploy — pointer moves (promotion and rollback)
# ============================================================================


class TestDeploy:
    @pytest.mark.asyncio
    async def test_deploy_points_team_at_version(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        dep = await backend.deploy('org-1', '=team/team-stag', 'acme.proj-1', 1, ACTOR)
        assert dep['teamId'] == dep['audience'] == '=team/team-stag'
        assert dep['version'] == 1
        assert dep['state'] == 'enabled'
        # Mutations return the JOINED record — scheduler.sync() keys off
        # projectId, so a raw internal dict here silently breaks scheduling.
        assert dep['projectId'] == 'acme.proj-1'
        assert dep['pipelineName'] == 'Invoice Ingest'

    @pytest.mark.asyncio
    async def test_deploy_persists_and_restamps_the_billing_team(self, backend):
        # The ABSOLUTE billing stamp: written at pointer time, re-stamped on
        # every pointer move, and returned on the joined record ('' on
        # records from before the field existed).
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        dep = await backend.deploy('org-1', '=user/u1', 'acme.proj-1', 1, ACTOR, 'team-dev')
        assert dep['billingTeamId'] == 'team-dev'
        # deploy() returns the joined record from the mutation path, which does
        # not prove the write landed — read it back from storage to assert both
        # the version pointer AND the billing stamp actually persisted.
        stored = await backend.get('org-1', '=user/u1', 'acme.proj-1')
        assert stored['version'] == 1
        assert stored['billingTeamId'] == 'team-dev'
        # A pointer move re-decides the stamp.
        dep = await backend.deploy('org-1', '=user/u1', 'acme.proj-1', 2, ACTOR, 'team-prod')
        assert dep['billingTeamId'] == 'team-prod'
        stored = await backend.get('org-1', '=user/u1', 'acme.proj-1')
        assert stored['version'] == 2
        assert stored['billingTeamId'] == 'team-prod'

    @pytest.mark.asyncio
    async def test_unpublished_version_refused(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        with pytest.raises(ValueError, match='not published'):
            await backend.deploy('org-1', '=team/team-stag', 'acme.proj-1', 7, ACTOR)

    @pytest.mark.asyncio
    async def test_two_teams_hold_independent_pointers(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-stag', 'acme.proj-1', 2, ACTOR)
        await backend.deploy('org-1', '=team/team-prod', 'acme.proj-1', 1, OTHER)

        stag = await backend.get('org-1', '=team/team-stag', 'acme.proj-1')
        prod = await backend.get('org-1', '=team/team-prod', 'acme.proj-1')
        assert (stag['version'], prod['version']) == (2, 1)

    @pytest.mark.asyncio
    async def test_rollback_is_a_pointer_move_with_an_honest_label(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-prod', 'acme.proj-1', 2, ACTOR)
        dep = await backend.deploy('org-1', '=team/team-prod', 'acme.proj-1', 1, OTHER)
        assert dep['version'] == 1

        history = (await backend.history('org-1', 'acme.proj-1', '=team/team-prod'))['rows']
        # Newest first: the downgrade is recorded as 'rollback', by whom.
        assert history[0]['action'] == 'rollback'
        assert history[0]['actor'] == OTHER
        assert history[0]['version'] == 1
        # Every row carries the stable append-order key (paging identity).
        assert [h['seq'] for h in history] == sorted((h['seq'] for h in history), reverse=True)

    @pytest.mark.asyncio
    async def test_history_ties_break_by_append_order(self, backend, monkeypatch):
        # Two mutations inside the clock's resolution get the SAME 'at'
        # stamp; ordering must still be newest-append-first (the DB backend
        # guarantees this via id.desc() — the file backend must match).
        import ai.account.deployment_backend as backend_mod

        monkeypatch.setattr(backend_mod.time, 'time', lambda: 1_000_000.0)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-prod', 'acme.proj-1', 2, ACTOR)
        await backend.deploy('org-1', '=team/team-prod', 'acme.proj-1', 1, OTHER)

        history = (await backend.history('org-1', 'acme.proj-1', '=team/team-prod'))['rows']
        # (Org-wide publish rows ride along in a team-filtered view.)
        assert [h['action'] for h in history] == ['rollback', 'deploy', 'publish', 'publish']

    @pytest.mark.asyncio
    async def test_history_is_a_paged_list_envelope(self, backend):
        # History is the unbounded audit surface: the BACKEND owns paging
        # and returns the standard {rows,total,page,pageSize} envelope.
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        for _ in range(4):
            await backend.deploy('org-1', '=team/team-prod', 'acme.proj-1', 1, ACTOR)

        page1 = await backend.history('org-1', 'acme.proj-1', None, {'page': 1, 'page_size': 2})
        page2 = await backend.history('org-1', 'acme.proj-1', None, {'page': 2, 'page_size': 2})
        assert (page1['total'], page1['page'], page1['pageSize']) == (5, 1, 2)
        assert len(page1['rows']) == 2 and len(page2['rows']) == 2
        # seq-descending across page boundaries: no overlap, no gaps.
        seqs = [r['seq'] for r in page1['rows'] + page2['rows']]
        assert seqs == sorted(seqs, reverse=True) and len(set(seqs)) == 4

        # Search and filters run inside the envelope too.
        publishes = await backend.history('org-1', 'acme.proj-1', None, {'search': 'publish'})
        assert [r['action'] for r in publishes['rows']] == ['publish']
        filtered = await backend.history('org-1', 'acme.proj-1', None, {'filters': {'action': 'deploy'}})
        assert filtered['total'] == 4


# ============================================================================
# State + soft remove
# ============================================================================


class TestState:
    @pytest.mark.asyncio
    async def test_disable_enable(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        deployed = await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        assert deployed['deployedAt'] is not None

        dep = await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'disabled', ACTOR)
        assert dep['state'] == 'disabled'
        # deployedAt is the POINTER-MOVE stamp — state flips never bump it.
        assert dep['deployedAt'] == deployed['deployedAt']
        dep = await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'enabled', ACTOR)
        assert dep['state'] == 'enabled'

        # History records the user verbs, not raw states.
        actions = [h['action'] for h in (await backend.history('org-1', 'acme.proj-1'))['rows']]
        assert 'disable' in actions and 'enable' in actions

    @pytest.mark.asyncio
    async def test_a_deploy_onto_a_disabled_deployment_leaves_it_disabled(self, backend):
        """The kill switch holds through a pointer move: nothing runs until it is enabled again.

        A publish onto a disabled deployment moved its pointer and set it enabled, so the next version
        ran on a deployment its owner had switched off. The pointer still moves; only enable lifts the switch.
        """
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'disabled', ACTOR)

        dep = await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 2, ACTOR)

        assert (dep['version'], dep['state']) == (2, 'disabled')
        # And a rollback is a pointer move like any other
        dep = await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        assert (dep['version'], dep['state']) == (1, 'disabled')
        # Enable is what lifts it
        dep = await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'enabled', ACTOR)
        assert (dep['version'], dep['state']) == (1, 'enabled')

    @pytest.mark.asyncio
    @pytest.mark.parametrize('state', ['errored', 'removed'])
    async def test_a_deploy_revives_an_errored_or_removed_deployment(self, backend, state):
        """Re-deploying is how an errored or a removed deployment comes back: the pointer move enables it."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', state, ACTOR)

        dep = await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)

        assert dep['state'] == 'enabled'

    @pytest.mark.asyncio
    async def test_a_state_write_that_names_a_version_leaves_another_version_alone(self, backend):
        """Failing first: the scheduler marked errored whatever version the deployment pointed at by then."""
        from ai.account.deployment_backend import DeploymentMoved

        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)

        # The version it points at: written
        dep = await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'disabled', ACTOR, only_version=1)
        assert dep['state'] == 'disabled'
        await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'enabled', ACTOR)

        # A publish moved it to version 2 meanwhile: the write that judged version 1 changes nothing
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 2, ACTOR)
        with pytest.raises(DeploymentMoved, match='version 2'):
            await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'errored', ACTOR, only_version=1)
        dep = await backend.get('org-1', '=team/team-1', 'acme.proj-1')
        assert (dep['version'], dep['state']) == (2, 'enabled')
        actions = [h['action'] for h in (await backend.history('org-1', 'acme.proj-1'))['rows']]
        assert 'errored' not in actions

    @pytest.mark.asyncio
    async def test_old_state_names_are_rejected(self, backend):
        # The pre-0007 vocabulary must not silently round-trip.
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        with pytest.raises(ValueError, match='invalid state'):
            await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'paused', ACTOR)
        with pytest.raises(ValueError, match='invalid state'):
            await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'active', ACTOR)

    @pytest.mark.asyncio
    async def test_soft_remove_hides_but_retains_everything(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'removed', ACTOR)

        # Hidden from reads...
        assert await backend.get('org-1', '=team/team-1', 'acme.proj-1') is None
        assert await backend.list_team('org-1', '=team/team-1') == []
        # ...but the registry and the audit trail survive in full.
        assert len(await backend.versions('org-1', 'acme.proj-1')) == 1
        actions = [h['action'] for h in (await backend.history('org-1', 'acme.proj-1'))['rows']]
        assert 'remove' in actions and 'publish' in actions

        # And a fresh deploy revives the team's deployment.
        dep = await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        assert dep['state'] == 'enabled'

    @pytest.mark.asyncio
    async def test_state_change_requires_existing_deployment(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        with pytest.raises(StorageError, match='No deployment'):
            await backend.set_state('org-1', '=team/team-x', 'acme.proj-1', 'disabled', ACTOR)


# ============================================================================
# Schedules
# ============================================================================


class TestSchedules:
    @pytest.mark.asyncio
    async def test_set_and_clear_per_source(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)

        dep = await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '*/5 * * * *', ACTOR)
        assert dep['schedules']['webhook_1']['cron'] == '*/5 * * * *'
        assert dep['schedules']['webhook_1']['paused'] is False
        assert dep['schedules']['webhook_1']['ttl'] is None

        # The run window ('fixed window') rides the schedule record.
        dep = await backend.schedule_set(
            'org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '*/5 * * * *', ACTOR, 1800
        )
        assert dep['schedules']['webhook_1']['ttl'] == 1800

        dep = await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', None, ACTOR)
        assert 'webhook_1' not in dep['schedules']

    @pytest.mark.asyncio
    async def test_pause_resume_one_schedule(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '*/5 * * * *', ACTOR, 900)

        # Pause keeps cron/ttl; resume flips it back.
        dep = await backend.schedule_set_paused('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', True, ACTOR)
        assert dep['schedules']['webhook_1']['paused'] is True
        assert dep['schedules']['webhook_1']['cron'] == '*/5 * * * *'
        assert dep['schedules']['webhook_1']['ttl'] == 900
        dep = await backend.schedule_set_paused('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', False, ACTOR)
        assert dep['schedules']['webhook_1']['paused'] is False

    @pytest.mark.asyncio
    async def test_pause_survives_cron_edit(self, backend):
        # Editing cron/ttl must NOT silently unpause a paused schedule.
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '*/5 * * * *', ACTOR)
        await backend.schedule_set_paused('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', True, ACTOR)

        dep = await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '@hourly', ACTOR, 600)
        assert dep['schedules']['webhook_1']['paused'] is True
        assert dep['schedules']['webhook_1']['cron'] == '@hourly'

    @pytest.mark.asyncio
    async def test_source_config_set_and_survives_schedule_edits(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)

        # Config on an UNSCHEDULED source creates the row with cron '' —
        # the 'manual' wire semantic, so nothing ever fires from it.
        dep = await backend.source_config_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', 'none', True, ACTOR)
        assert dep['schedules']['webhook_1']['traceLevel'] == 'none'
        assert dep['schedules']['webhook_1']['debugOut'] is True
        assert dep['schedules']['webhook_1']['cron'] == ''

        # Setting a schedule keeps the config; clearing it keeps the row
        # BECAUSE config is still set (cron returns to '').
        dep = await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '@hourly', ACTOR, 600)
        assert dep['schedules']['webhook_1']['traceLevel'] == 'none'
        assert dep['schedules']['webhook_1']['debugOut'] is True
        dep = await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', None, ACTOR)
        assert dep['schedules']['webhook_1']['cron'] == ''
        assert dep['schedules']['webhook_1']['traceLevel'] == 'none'

        # Clearing the config back to defaults, then the schedule: row gone.
        await backend.source_config_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', None, False, ACTOR)
        dep = await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', None, ACTOR)
        assert 'webhook_1' not in dep['schedules']

    @pytest.mark.asyncio
    async def test_pause_requires_existing_schedule(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        with pytest.raises(StorageError, match='No schedule'):
            await backend.schedule_set_paused('org-1', '=team/team-1', 'acme.proj-1', 'ghost_1', True, ACTOR)

    @pytest.mark.asyncio
    async def test_mark_run_stamps_last_fired(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR)
        await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '@hourly', ACTOR)

        await backend.mark_run('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1')
        dep = await backend.get('org-1', '=team/team-1', 'acme.proj-1')
        assert dep['schedules']['webhook_1']['lastRunAt'] is not None


# ============================================================================
# Artifact integrity
# ============================================================================


class TestArtifact:
    @pytest.mark.asyncio
    async def test_artifact_round_trips_and_verifies(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        pipeline = await backend.artifact('org-1', 'acme.proj-1', 1)
        assert pipeline['name'] == 'Invoice Ingest'

    @pytest.mark.asyncio
    async def test_tampered_artifact_refuses_to_load(self, backend, store):
        entry = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        # Tamper with the stored bytes AFTER publish — the registry sha256
        # must catch it, because what was tested must be what runs.
        await store.write_file(entry['artifactPath'], '{"project_id": "proj-1", "evil": true}')
        with pytest.raises(StorageError, match='sha256 mismatch'):
            await backend.artifact('org-1', 'acme.proj-1', 1)

    @pytest.mark.asyncio
    async def test_unknown_version_refuses(self, backend):
        with pytest.raises(StorageError, match='not in the registry'):
            await backend.artifact('org-1', 'acme.proj-1', 3)

    def test_artifact_paths_are_content_unique(self):
        # The content hash in the filename is what makes concurrent
        # publishers race-safe: two racers allocating the SAME version
        # number with different pipelines write DIFFERENT files, so the
        # CAS loser's artifact can never overwrite the winner's.
        a = artifact_path('org-1', 'acme.proj-1', 1, 'a' * 64)
        b = artifact_path('org-1', 'acme.proj-1', 1, 'b' * 64)
        assert a != b


# ============================================================================
# deploy delete — one version's storage goes while nothing points at it
# ============================================================================


async def _write_content(store, entry):
    """Lay the content dir beside the registry JSON the way the doors do (bundle/source/dist/build.log)."""
    content_dir = artifact_content_dir(entry['artifactPath'])
    for rel in ('bundle/app.zip', 'source/package.json', 'dist/index.html', 'build.log'):
        await store.write_file(f'{content_dir}/{rel}', rel)
    return content_dir


class TestDeleteVersion:
    @pytest.mark.asyncio
    async def test_free_version_loses_every_path_and_the_number_is_never_reused(self, backend, store):
        """Plan 2.3: the registry JSON, the whole sibling content dir and the
        registry entry are gone; the history keeps the deploy line and gains
        the delete line; the next deploy takes a HIGHER number.
        """
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR, 'first')
        v2 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR, 'second')
        content_dir = await _write_content(store, v2)
        assert await store.list_files(content_dir + '/')

        result = await backend.delete_version('org-1', 'acme.brandy', 2, OTHER)
        assert result['deleted'] is True and (result['version'], result['kind']) == (2, 'app')
        assert result['sha256'] == v2['sha256']

        # Every path the version owned is gone: the JSON, the content tree,
        # the directory itself (the filesystem store removes it whole).
        with pytest.raises(StorageNotFoundError):
            await store.read_file(v2['artifactPath'])
        assert await store.list_files(content_dir + '/') == []
        assert not os.path.isdir(os.path.join(store._root_path, content_dir))
        # The registry entry is gone; v1 and its bytes are untouched.
        assert [v['version'] for v in await backend.versions('org-1', 'acme.brandy')] == [1]
        assert await store.read_file(v1['artifactPath'])

        # History: the deploy line stays, a delete line (who, when, what) is added.
        rows = (await backend.history('org-1', 'acme.brandy'))['rows']
        delete_rows = [r for r in rows if r['action'] == 'delete']
        assert len(delete_rows) == 1
        assert delete_rows[0]['version'] == 2 and delete_rows[0]['actor'] == OTHER
        assert delete_rows[0]['data'] == {'sha256': v2['sha256'], 'kind': 'app'}
        assert [r['version'] for r in rows if r['action'] == 'publish'] == [2, 1]

        # The number is never reused: the next deploy is v3, not v2.
        v3 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR, 'third')
        assert v3['version'] == 3

    @pytest.mark.asyncio
    async def test_pinned_version_is_refused_naming_the_rung(self, backend, store):
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        await _write_content(store, v1)
        await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_TEAM, 1, {'name': 'B'}, ACTOR)
        await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_PUBLIC, 1, {'name': 'B'}, ACTOR)
        # Each rung by the handle the server composes; with no reader a team
        # it cannot name reads by id
        with pytest.raises(ValueError, match=r'v1 is published to =team/team-1, @public; unpublish it first'):
            await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        # Nothing moved: the bytes and the entry are intact.
        assert await store.read_file(v1['artifactPath'])
        assert [v['version'] for v in await backend.versions('org-1', 'acme.brandy')] == [1]

        # A pipe's team pointer pins the same way; a soft-removed pointer does not.
        p1 = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR, 'team-1')
        with pytest.raises(ValueError, match='=team/team-1'):
            await backend.delete_version('org-1', 'acme.proj-1', 1, ACTOR)
        await backend.set_state('org-1', '=team/team-1', 'acme.proj-1', 'removed', ACTOR)
        assert (await backend.delete_version('org-1', 'acme.proj-1', 1, ACTOR))['deleted'] is True
        with pytest.raises(StorageNotFoundError):
            await store.read_file(p1['artifactPath'])

    @pytest.mark.asyncio
    async def test_version_in_review_is_refused(self, backend):
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        await backend.set_artifact_state('org-1', 'acme.brandy', 1, 'submit', ACTOR)
        with pytest.raises(ValueError, match='v1 is in review; withdraw it first'):
            await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        # Withdrawn, it is free again.
        await backend.set_artifact_state('org-1', 'acme.brandy', 1, 'private', ACTOR)
        assert (await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR))['deleted'] is True

    @pytest.mark.asyncio
    async def test_building_version_is_refused(self, backend):
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        for status in ('queued', 'building'):
            await backend.set_build('org-1', 'acme.brandy', 1, {'status': status})
            with pytest.raises(ValueError, match='v1 is still building; wait for the build to finish'):
                await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        # A finished build (ok or failed) no longer holds the version.
        await backend.set_build('org-1', 'acme.brandy', 1, {'status': 'failed'})
        assert (await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR))['deleted'] is True

    @pytest.mark.asyncio
    async def test_unknown_version_and_bad_arguments_refuse(self, backend):
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        with pytest.raises(StorageError, match='v7: not in the registry'):
            await backend.delete_version('org-1', 'acme.brandy', 7, ACTOR)
        with pytest.raises(ValueError, match='positive integer'):
            await backend.delete_version('org-1', 'acme.brandy', 0, ACTOR)
        with pytest.raises(StorageError, match='not in the registry'):
            await backend.delete_version('org-1', 'acme.nothing', 1, ACTOR)

    @pytest.mark.asyncio
    async def test_versions_rows_carry_deletable_from_the_same_checks(self, backend):
        """The card draws its delete mark from ``deletable`` alone: it is the
        verb's refusal check evaluated on every row of the version strip.
        """
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)  # v1: pinned below
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)  # v2: in review
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)  # v3: building
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)  # v4: free
        await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_USER, 1, {'name': 'B'}, ACTOR)
        await backend.set_artifact_state('org-1', 'acme.brandy', 2, 'submit', ACTOR)
        await backend.set_build('org-1', 'acme.brandy', 3, {'status': 'queued'})
        rows = await backend.versions('org-1', 'acme.brandy')
        assert [(r['version'], r['deletable']) for r in rows] == [(4, True), (3, False), (2, False), (1, False)]
        # A disabled pin still pins; a soft-removed one frees the version.
        await backend.publish_set_state('org-1', 'app', 'acme.brandy', AUD_USER, 'disabled', ACTOR)
        assert [r['deletable'] for r in await backend.versions('org-1', 'acme.brandy') if r['version'] == 1] == [False]
        await backend.publish_set_state('org-1', 'app', 'acme.brandy', AUD_USER, 'removed', ACTOR)
        assert [r['deletable'] for r in await backend.versions('org-1', 'acme.brandy') if r['version'] == 1] == [True]

    @pytest.mark.asyncio
    async def test_delete_commits_the_meta_before_the_bytes_go(self, backend, store, monkeypatch):
        """The registry forgets the version FIRST; the content tree goes next and the registry JSON last."""
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        content_dir = await _write_content(store, v1)
        order = []
        real_tree, real_file = store.delete_tree, store.delete_file

        async def spy_tree(prefix):
            order.append(('tree', prefix, [v['version'] for v in await backend.versions('org-1', 'acme.brandy')]))
            return await real_tree(prefix)

        async def spy_file(filename, expected_version=None):
            order.append(('file', filename, [v['version'] for v in await backend.versions('org-1', 'acme.brandy')]))
            return await real_file(filename, expected_version)

        monkeypatch.setattr(store, 'delete_tree', spy_tree)
        monkeypatch.setattr(store, 'delete_file', spy_file)
        assert (await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR))['deleted'] is True
        # Both byte deletes saw a registry that had ALREADY forgotten v1; tree before JSON.
        assert [(kind, path) for kind, path, _ in order] == [('tree', content_dir), ('file', v1['artifactPath'])]
        assert all(seen == [] for _, _, seen in order)

    @pytest.mark.asyncio
    async def test_delete_retries_after_a_content_tree_failure(self, backend, store, monkeypatch):
        """A store failure on the tree leaves the JSON (the marker) and names the leftover; the retry finishes."""
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        content_dir = await _write_content(store, v1)
        real_tree = store.delete_tree

        async def failing_tree(prefix):
            raise StorageError('disk went away')

        monkeypatch.setattr(store, 'delete_tree', failing_tree)
        with pytest.raises(StorageError, match=rf'removed from the registry.*{content_dir}.*run deploy delete again'):
            await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        # The registry is already right; the bytes linger.
        assert await backend.versions('org-1', 'acme.brandy') == []
        assert await store.read_file(v1['artifactPath'])
        assert await store.list_files(content_dir + '/')

        monkeypatch.setattr(store, 'delete_tree', real_tree)
        result = await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        assert result['deleted'] is True and result['sha256'] == v1['sha256'] and result['kind'] == 'app'
        with pytest.raises(StorageNotFoundError):
            await store.read_file(v1['artifactPath'])
        assert await store.list_files(content_dir + '/') == []
        rows = (await backend.history('org-1', 'acme.brandy'))['rows']
        assert [r['version'] for r in rows if r['action'] == 'delete'] == [1]  # one delete line, not two

    @pytest.mark.asyncio
    async def test_delete_retries_after_a_registry_json_failure(self, backend, store, monkeypatch):
        """The tree is gone, the JSON failed: the error names the JSON and the retry removes it."""
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        content_dir = await _write_content(store, v1)
        real_file = store.delete_file

        async def failing_file(filename, expected_version=None):
            raise StorageError('permission denied')

        monkeypatch.setattr(store, 'delete_file', failing_file)
        with pytest.raises(StorageError, match=rf'{v1["artifactPath"]}.*run deploy delete again'):
            await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        assert await store.list_files(content_dir + '/') == []
        assert await store.read_file(v1['artifactPath'])

        monkeypatch.setattr(store, 'delete_file', real_file)
        assert (await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR))['deleted'] is True
        with pytest.raises(StorageNotFoundError):
            await store.read_file(v1['artifactPath'])

    @pytest.mark.asyncio
    async def test_delete_is_idempotent_once_the_bytes_are_gone(self, backend, store):
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        await _write_content(store, v1)
        first = await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        again = await backend.delete_version('org-1', 'acme.brandy', 1, OTHER)
        assert again['deleted'] is True and again['deletedAt'] == first['deletedAt']
        assert (again['sha256'], again['kind']) == (v1['sha256'], 'app')
        rows = (await backend.history('org-1', 'acme.brandy'))['rows']
        assert [r['actor'] for r in rows if r['action'] == 'delete'] == [ACTOR]  # the retry wrote nothing
        # A version that never existed is still "not in the registry".
        with pytest.raises(StorageError, match='v9: not in the registry'):
            await backend.delete_version('org-1', 'acme.brandy', 9, ACTOR)

    @pytest.mark.asyncio
    async def test_delete_persists_the_inferred_kind_of_a_legacy_meta(self, backend, store):
        """B37: deleting a pre-C.17 meta's last version must not free the name for another kind."""
        v1 = await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        # A pre-C.17 meta carries no top-level kind: strip it as the upgrade finds it.
        path = backend._meta_path('org-1', 'acme.brandy')
        meta = json.loads(await store.read_file(path))
        del meta['kind']
        await store.write_file(path, json.dumps(meta))

        await backend.delete_version('org-1', 'acme.brandy', 1, ACTOR)
        assert json.loads(await store.read_file(path))['kind'] == 'app'
        assert await backend.versions('org-1', 'acme.brandy') == []
        with pytest.raises(ValueError, match="'acme.brandy' is already an app in this organization"):
            await backend.publish('org-1', 'acme.brandy', {**PIPE, 'project_id': 'brandy'}, ACTOR)
        # The name's own kind still deploys, at a never-reused number.
        assert (await backend.publish('org-1', 'acme.brandy', APP, ACTOR))['version'] == 2
        assert v1['version'] == 1

    @pytest.mark.asyncio
    async def test_delete_never_frees_the_number_of_a_legacy_meta(self, backend, store):
        """A meta with no nextVersion keeps the number of its deleted highest version: the next publish is past it."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        # A meta written before the counter existed carries none: strip it as the upgrade finds it
        path = backend._meta_path('org-1', 'acme.proj-1')
        meta = json.loads(await store.read_file(path))
        del meta['nextVersion']
        await store.write_file(path, json.dumps(meta))

        await backend.delete_version('org-1', 'acme.proj-1', 1, ACTOR)
        assert (await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR))['version'] == 2

    def test_delete_block_of_is_the_shared_rule(self):
        """Both editions refuse through this one function (the saas twin imports it)."""
        free = {'version': 5, 'state': 'private', 'metadata': {'build': {'status': 'ok'}}}
        assert delete_block_of(free, []) == ''
        # A stored handle is ignored; the stored display name names the team
        pin = {'audience': {'type': 'team', 'id': 't-1', 'name': 'Production', 'handle': '@team/Production'}}
        assert delete_block_of(free, [pin]) == 'v5 is published to @Production; unpublish it first'
        personal = {'audience': {'type': 'user', 'id': 'u-1'}}
        assert delete_block_of(free, [personal]) == 'v5 is published to Personal; unpublish it first'
        assert delete_block_of({**free, 'state': 'submit'}, []) == 'v5 is in review; withdraw it first'
        building = {**free, 'metadata': {'build': {'status': 'building'}}}
        assert delete_block_of(building, []) == 'v5 is still building; wait for the build to finish'
        # A failed deployment is never pinned by a stale in-flight build status.
        assert delete_block_of({**building, 'state': 'failed'}, []) == ''
        assert delete_block_of({**free, 'state': 'failed', 'metadata': {'build': {'status': 'queued'}}}, []) == ''
        # The pin outranks the other reasons: unpublishing is the first step.
        assert 'unpublish' in delete_block_of({**building, 'state': 'submit'}, [pin])
        assert 'platform-seeded' in delete_block_of({**free, 'comment': 'Platform seed'}, [])

    def test_audience_display_stores_the_pair_and_name_and_never_a_handle(self):
        """The stored payload goes through audience.py: a stored handle is dropped, the store's id too."""
        stored = audience_display({'type': 'team', 'id': 't-1', 'name': 'Production', 'handle': '@team/Production'})
        assert stored == {'type': 'team', 'id': 't-1', 'name': 'Production'}
        assert audience_display({'type': 'public', 'id': 'x'}) == {'type': 'public', 'id': '', 'name': ''}
        with pytest.raises(ValueError):
            audience_display({'type': 'everyone', 'id': 'x'})

    def test_audience_handle_is_composed_for_the_reader(self):
        """The owner reads @me, anyone else Personal; a team by the reader's name, the stored one, or its id."""
        user = {'type': 'user', 'id': 'u-1'}
        assert audience_handle(user, caller_id='u-1') == '@me'
        assert audience_handle(user, caller_id='u-2') == 'Personal'
        team = {'type': 'team', 'id': 't-1', 'name': 'Old name', 'handle': '@team/Old name'}
        assert audience_handle(team, team_names={'t-1': 'Production'}) == '@Production'
        assert audience_handle({'type': 'team', 'id': 't-1'}) == '=team/t-1'
        assert audience_handle({'type': 'public', 'id': ''}) == '@public'


# ============================================================================
# Scheduler feed
# ============================================================================


class TestIterEnabled:
    @pytest.mark.asyncio
    async def test_yields_only_enabled_deployments_across_orgs(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-a', 'acme.proj-1', 1, ACTOR)
        await backend.deploy('org-1', '=team/team-b', 'acme.proj-1', 1, ACTOR)
        await backend.set_state('org-1', '=team/team-b', 'acme.proj-1', 'disabled', ACTOR)

        await backend.publish('org-2', 'other.proj-9', {**PIPE, 'project_id': 'proj-9'}, OTHER)
        await backend.deploy('org-2', '=team/team-z', 'other.proj-9', 1, OTHER)

        seen = [(d['orgId'], d['teamId'], d['projectId']) async for d in backend.iter_enabled()]
        assert ('org-1', '=team/team-a', 'acme.proj-1') in seen
        assert ('org-2', '=team/team-z', 'other.proj-9') in seen
        assert all(t != '=team/team-b' for _, t, _p in seen)

    @pytest.mark.asyncio
    async def test_fresh_store_yields_nothing(self, backend):
        # A store with no orgs/ tree yet (fresh install) must not break the
        # scheduler feed — iter_enabled swallows the StorageError and yields
        # nothing instead of raising.
        assert [d async for d in backend.iter_enabled()] == []


# ============================================================================
# The store slot — a pipe's @public pointer (plan 10.1, 2026-11-20)
# ============================================================================


class TestStoreSlot:
    @pytest.mark.asyncio
    async def test_a_pipe_points_the_store_at_a_version_with_its_billing_stamp(self, backend):
        # The store is a pipe's audience like any other: the pointer lives in
        # the public slot of the one publish map and carries its stamp.
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        dep = await backend.deploy('org-1', '@public', 'acme.proj-1', 1, ACTOR, 'team-dev')
        assert (dep['teamId'], dep['version'], dep['state'], dep['billingTeamId']) == (
            '@public',
            1,
            'enabled',
            'team-dev',
        )
        stored = await backend.get('org-1', '@public', 'acme.proj-1')
        assert (stored['teamId'], stored['billingTeamId']) == ('@public', 'team-dev')
        # The row is THE public publish of the map, not a team named '@public'
        rows = await backend.publish_of_app('org-1', 'pipe', 'acme.proj-1')
        assert [r['audience'] for r in rows] == [{'type': 'public', 'id': ''}]

    @pytest.mark.asyncio
    async def test_the_list_returns_the_store_row_beside_the_other_slots(self, backend):
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-a', 'acme.proj-1', 1, ACTOR, 'team-a')
        await backend.deploy('org-1', '=user/u1', 'acme.proj-1', 1, ACTOR, 'team-a')
        await backend.deploy('org-1', '@public', 'acme.proj-1', 1, ACTOR, 'team-a')
        assert sorted(d['teamId'] for d in await backend.list_team('org-1')) == ['=team/team-a', '=user/u1', '@public']
        assert [d['teamId'] for d in await backend.list_team('org-1', '@public')] == ['@public']
        # An app's store publish stays out of the pipe list
        await backend.publish('org-1', 'acme.brandy', {'kind': 'app', 'appId': 'acme.brandy', 'name': 'B'}, ACTOR)
        await backend.publish_set('org-1', 'app', 'acme.brandy', {'type': 'public', 'id': ''}, 1, {}, ACTOR)
        assert all(d['projectId'] == 'acme.proj-1' for d in await backend.list_team('org-1'))

    @pytest.mark.asyncio
    async def test_a_schedule_on_the_store_slot_is_kept_fed_and_billed_to_the_stamp(self, backend):
        # Any published pipe can be scheduled: the store slot takes a
        # schedule, the scheduler feed carries it, and the record the fire
        # reads names the billing team stamped when it was published.
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '@public', 'acme.proj-1', 1, ACTOR, 'team-dev')
        dep = await backend.schedule_set('org-1', '@public', 'acme.proj-1', 'webhook_1', '0 2 * * *', ACTOR, 3600)
        assert dep['schedules']['webhook_1']['cron'] == '0 2 * * *'
        fed = [d async for d in backend.iter_enabled() if d['teamId'] == '@public']
        assert [(d['projectId'], d['schedules']['webhook_1']['cron']) for d in fed] == [('acme.proj-1', '0 2 * * *')]
        fired = await backend.get('org-1', '@public', 'acme.proj-1')
        assert fired['billingTeamId'] == 'team-dev'
        # Unpublishing the store row stops the feed
        await backend.set_state('org-1', '@public', 'acme.proj-1', 'removed', ACTOR)
        assert [d async for d in backend.iter_enabled() if d['teamId'] == '@public'] == []


# ============================================================================
# The name row and the one publish map (plan 2.3, 10.1 — C.17)
# ============================================================================


class TestNameRow:
    @pytest.mark.asyncio
    async def test_a_name_keeps_its_kind(self, backend):
        """One namespace across kinds (B37): the first deploy fixes the kind, the other kinds are refused."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        app_under_the_pipes_name = {'kind': 'app', 'appId': 'acme.proj-1', 'name': 'Brandy', 'appVersion': '1.0.0'}
        with pytest.raises(ValueError, match='already a pipe in this organization'):
            await backend.publish('org-1', 'acme.proj-1', app_under_the_pipes_name, ACTOR)
        # Nothing was written for the refused kind
        assert [v['version'] for v in await backend.versions('org-1', 'acme.proj-1')] == [1]

    @pytest.mark.asyncio
    async def test_the_kind_lookup_reads_each_names_row(self, backend):
        """A pipe row is a pipe, an app row an app; a name with no row, or no valid name, is absent (plan 9.1, G2)."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)

        kinds = await backend.kinds_of('org-1', ['acme.proj-1', 'acme.brandy', 'acme.unknown', '../x', 'acme.proj-1'])

        assert kinds == {'acme.proj-1': 'pipe', 'acme.brandy': 'app'}
        # Another org's tree holds neither name
        assert await backend.kinds_of('org-2', ['acme.proj-1']) == {}

    @pytest.mark.asyncio
    async def test_the_kind_lookup_reads_a_legacy_meta_by_its_versions(self, backend, store):
        """A pre-C.17 meta without a top-level kind answers its newest version's kind, as publish reads it."""
        import json

        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        path = backend._meta_path('org-1', 'acme.brandy')
        meta = json.loads(await store.read_file(path))
        del meta['kind']
        await store.write_file(path, json.dumps(meta))

        assert await backend.kinds_of('org-1', ['acme.brandy']) == {'acme.brandy': 'app'}

    @pytest.mark.asyncio
    async def test_versions_come_from_the_name_row(self, backend, store):
        """The meta IS the name row: its nextVersion hands out the numbers and is never decremented."""
        import json

        for _ in range(3):
            await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        assert [v['version'] for v in await backend.versions('org-1', 'acme.proj-1')] == [3, 2, 1]
        meta = json.loads(await store.read_file(backend._meta_path('org-1', 'acme.proj-1')))
        assert (meta['kind'], meta['nextVersion']) == ('pipe', 4)

    @pytest.mark.asyncio
    async def test_pointer_rows_are_publish_rows(self, backend):
        """A team or personal pointer is a row of the one publish map, read back by kind (plan 10.1)."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR, 'team-1')
        await backend.deploy('org-1', '=user/user-1', 'acme.proj-1', 1, ACTOR, 'team-home')

        rows = {r['audience']['type']: r for r in await backend.publish_of_app('org-1', 'pipe', 'acme.proj-1')}
        assert set(rows) == {'team', 'user'}
        assert (rows['team']['audience']['id'], rows['team']['billingTeamId']) == ('team-1', 'team-1')
        assert (rows['user']['audience']['id'], rows['user']['billingTeamId']) == ('user-1', 'team-home')
        assert all(
            (r['kind'], r['version'], r['state'], r['artifactState']) == ('pipe', 1, 'enabled', 'private')
            for r in rows.values()
        )
        assert all(r['projectId'] == 'acme.proj-1' for r in rows.values())
        # The one map answers by kind: the pipe's rows are no app's rows
        assert await backend.publish_get('org-1', 'app', 'acme.proj-1', AUD_TEAM) is None
        assert (await backend.publish_get('org-1', 'pipe', 'acme.proj-1', AUD_TEAM))['version'] == 1

    @pytest.mark.asyncio
    async def test_publish_set_keeps_a_pointers_schedules_and_billing(self, backend):
        """Repointing a pipe row through publish_set keeps what the pointer verbs stamped."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        await backend.deploy('org-1', '=team/team-1', 'acme.proj-1', 1, ACTOR, 'team-1')
        await backend.schedule_set('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1', '@hourly', ACTOR)

        row = await backend.publish_set('org-1', 'pipe', 'acme.proj-1', AUD_TEAM, 2, {'name': 'Invoice Ingest'}, ACTOR)
        assert (row['version'], row['billingTeamId']) == (2, 'team-1')
        dep = await backend.get('org-1', '=team/team-1', 'acme.proj-1')
        assert dep['version'] == 2 and dep['schedules']['webhook_1']['cron'] == '@hourly'
        # And a version of the wrong kind is refused
        with pytest.raises(ValueError, match='not a app'):
            await backend.publish_set('org-1', 'app', 'acme.proj-1', AUD_TEAM, 2, {}, ACTOR)

    @pytest.mark.asyncio
    async def test_a_legacy_meta_folds_its_deployments_into_the_publish_map(self, backend, store):
        """A pre-C.17 file's team pointers read as publish rows, and the next write drops the old dict."""
        import json

        entry = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        path = backend._meta_path('org-1', 'acme.proj-1')
        meta = json.loads(await store.read_file(path))
        meta.pop('publishes', None)
        meta['deployments'] = {
            'team-a': {
                'teamId': 'team-a',
                'version': entry['version'],
                'state': 'enabled',
                'billingTeamId': 'team-a',
                'schedules': {'webhook_1': {'cron': '@daily', 'paused': False}},
                'createdAt': 1.0,
                'createdBy': ACTOR,
                'updatedAt': 2.0,
                'updatedBy': ACTOR,
                'deployedAt': 2.0,
            }
        }
        await store.write_file(path, json.dumps(meta))

        dep = await backend.get('org-1', '=team/team-a', 'acme.proj-1')
        assert (dep['teamId'], dep['version'], dep['billingTeamId'], dep['deployedAt']) == (
            '=team/team-a',
            1,
            'team-a',
            2.0,
        )
        assert dep['schedules']['webhook_1']['cron'] == '@daily'
        rows = await backend.publish_of_app('org-1', 'pipe', 'acme.proj-1')
        assert [(r['audience']['type'], r['audience']['id']) for r in rows] == [('team', 'team-a')]
        feed = [d async for d in backend.iter_enabled()]
        assert [(d['teamId'], d['projectId']) for d in feed] == [('=team/team-a', 'acme.proj-1')]

        await backend.set_state('org-1', '=team/team-a', 'acme.proj-1', 'disabled', ACTOR)
        rewritten = json.loads(await store.read_file(path))
        assert 'deployments' not in rewritten and rewritten['publishes']['=team/team-a']['state'] == 'disabled'

    @pytest.mark.asyncio
    async def test_a_legacy_meta_without_a_kind_still_keeps_its_kind(self, backend, store):
        """A pre-C.17 meta carries no top-level kind: its versions say what the name is, and another kind is refused."""
        import json

        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        path = backend._meta_path('org-1', 'acme.proj-1')
        meta = json.loads(await store.read_file(path))
        del meta['kind']
        del meta['nextVersion']
        await store.write_file(path, json.dumps(meta))

        app_under_the_pipes_name = {'kind': 'app', 'appId': 'acme.proj-1', 'name': 'Brandy', 'appVersion': '1.0.0'}
        with pytest.raises(ValueError, match='already a pipe in this organization'):
            await backend.publish('org-1', 'acme.proj-1', app_under_the_pipes_name, ACTOR)
        assert [v['version'] for v in await backend.versions('org-1', 'acme.proj-1')] == [1]
        # The same kind keeps publishing, numbered past the highest version
        again = await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        assert again['version'] == 2
        assert json.loads(await store.read_file(path))['kind'] == 'pipe'

    @pytest.mark.asyncio
    async def test_a_legacy_publish_row_without_a_kind_reads_as_its_versions_kind(self, backend, store):
        """A pre-C.17 app publish row carries no kind: it is read, and returned, as the app it points at."""
        import json

        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        await backend.publish_set('org-1', 'app', 'acme.brandy', AUD_PUBLIC, 1, {'name': 'Brandy'}, ACTOR)
        path = backend._meta_path('org-1', 'acme.brandy')
        meta = json.loads(await store.read_file(path))
        del meta['publishes']['@public']['kind']
        await store.write_file(path, json.dumps(meta))

        row = await backend.publish_get('org-1', 'app', 'acme.brandy', AUD_PUBLIC)
        assert row is not None and row['kind'] == 'app'
        assert [r['kind'] for r in await backend.publish_of_app('org-1', 'app', 'acme.brandy')] == ['app']
        assert [r['kind'] for r in await backend.publish_list('org-1', 'app', [AUD_PUBLIC])] == ['app']
        assert await backend.publish_get('org-1', 'pipe', 'acme.brandy', AUD_PUBLIC) is None

    @pytest.mark.asyncio
    async def test_a_storage_failure_propagates_instead_of_reading_as_no_project(self, store):
        """Only a MISSING meta is 'no project'; a store that is down raises through the readers."""

        class _DownStore(type(store)):
            """The throwaway store with its reads broken."""

            async def read_file(self, filename):
                raise StorageError('storage unavailable')

            async def read_file_with_metadata(self, filename):
                raise StorageError('storage unavailable')

        backend = FileDeploymentBackend(_DownStore(f'filesystem://{store._root_path}'))
        with pytest.raises(StorageError, match='storage unavailable'):
            await backend.publish_of_app('org-1', 'pipe', 'acme.proj-1')
        with pytest.raises(StorageError, match='storage unavailable'):
            await backend.get('org-1', '=team/team-1', 'acme.proj-1')
        # A desktop never reads a pipe as an app because the store was down
        with pytest.raises(StorageError, match='storage unavailable'):
            await backend.kinds_of('org-1', ['acme.proj-1'])
        # A publish never treats a broken read as a fresh project
        with pytest.raises(StorageError, match='storage unavailable'):
            await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('payload', 'match'),
        [
            pytest.param(b'{"projectId": "acme.proj-1"', 'corrupt meta', id='truncated'),
            pytest.param(b'{not json', 'corrupt meta', id='invalid-json'),
            pytest.param(b'\xff\xfe', 'Failed to read file', id='invalid-utf8'),
            pytest.param(b'null', 'corrupt meta', id='json-null'),
            pytest.param(b'[]', 'corrupt meta', id='json-array'),
        ],
    )
    async def test_corrupt_meta_propagates_storage_error_instead_of_reading_as_no_project(
        self, store, backend, payload, match
    ):
        """A corrupt or non-object meta.json fails closed so callers never fall through to another rung."""
        await backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR)
        meta_file = store._get_full_path('orgs/org-1/files/.deployments/acme.proj-1/meta.json')
        meta_file.write_bytes(payload)

        with pytest.raises(StorageError, match=match):
            await backend.publish_of_app('org-1', 'pipe', 'acme.proj-1')
        with pytest.raises(StorageError, match=match):
            await backend.get('org-1', '=team/team-1', 'acme.proj-1')
        with pytest.raises(StorageError, match=match):
            await backend.versions('org-1', 'acme.proj-1')

    @pytest.mark.asyncio
    async def test_a_listing_failure_propagates_instead_of_reading_as_no_projects(self, store):
        """Only a MISSING deployments tree is 'no projects'; a listing that fails raises through every walk."""

        class _DownListing(type(store)):
            """The throwaway store with its directory listing broken."""

            async def list_entries(self, *args, **kwargs):
                raise StorageError('listing unavailable')

        backend = FileDeploymentBackend(_DownListing(f'filesystem://{store._root_path}'))
        with pytest.raises(StorageError, match='listing unavailable'):
            await backend.publish_list('org-1', 'pipe', [AUD_PUBLIC])
        with pytest.raises(StorageError, match='listing unavailable'):
            await backend.list_team('org-1', None)

    @pytest.mark.asyncio
    async def test_a_missing_deployments_tree_is_no_projects(self, store, backend):
        """A fresh store (no tree at all, or a store that reports the prefix missing) lists nothing."""
        assert await backend.publish_list('org-1', 'pipe', [AUD_PUBLIC]) == []
        assert await backend.list_team('org-1', None) == []

        class _NoTree(type(store)):
            """A store that reports the deployments prefix as not found."""

            async def list_entries(self, *args, **kwargs):
                raise StorageNotFoundError('no such prefix')

        fresh = FileDeploymentBackend(_NoTree(f'filesystem://{store._root_path}'))
        assert await fresh.publish_list('org-1', 'pipe', [AUD_PUBLIC]) == []
        assert await fresh.list_team('org-1', None) == []


# ============================================================================
# Build recovery scan: one org's failure never costs the others
# ============================================================================


class TestScanBuilds:
    @staticmethod
    async def _queued_app(backend, org_id):
        """One app version in ``org_id`` whose build was left 'queued'."""
        await backend.publish(org_id, 'acme.brandy', APP, ACTOR)
        await backend.set_build(org_id, 'acme.brandy', 1, {'status': 'queued'})

    @staticmethod
    def _down_for(store, broken, attempts):
        """A store whose deployments listing fails for the orgs in ``broken`` (each call counted)."""

        class _PartlyDown(type(store)):
            """The throwaway store with some orgs' deployments trees unreadable."""

            async def list_entries(self, prefix, *args, **kwargs):
                for org_id in broken:
                    if prefix.startswith(f'orgs/{org_id}/'):
                        attempts.append(org_id)
                        raise StorageError(f'{org_id} unavailable')
                return await super().list_entries(prefix, *args, **kwargs)

        return _PartlyDown(f'filesystem://{store._root_path}')

    @pytest.mark.asyncio
    async def test_a_later_orgs_failure_keeps_the_earlier_orgs_matches_and_is_logged(self, store, backend, monkeypatch):
        """org-a's queued build is returned although org-b's tree cannot be listed; the failure is logged by org."""
        import ai.account.deployment_backend as backend_mod

        await self._queued_app(backend, 'org-a')
        await self._queued_app(backend, 'org-b')
        logged = []
        monkeypatch.setattr(backend_mod, 'error', lambda message: logged.append(message))
        monkeypatch.setattr(backend_mod, '_SCAN_RETRY_DELAYS', (0.0, 0.0))
        attempts = []

        scanning = FileDeploymentBackend(self._down_for(store, {'org-b'}, attempts))
        rows = await scanning.scan_builds(('queued', 'building'))

        assert rows == [{'orgId': 'org-a', 'projectId': 'acme.brandy', 'version': 1}]
        # One pass plus the two bounded retries, then it gives up and says so
        assert attempts == ['org-b', 'org-b', 'org-b']
        assert any('org org-b' in m and 'org-b unavailable' in m for m in logged)
        assert any('gave up on org org-b' in m for m in logged)

    @pytest.mark.asyncio
    async def test_an_org_that_recovers_on_a_retry_pass_is_returned(self, store, backend, monkeypatch):
        """A transient failure is retried in the same process; the org's builds come back on the next pass."""
        import ai.account.deployment_backend as backend_mod

        await self._queued_app(backend, 'org-a')
        await self._queued_app(backend, 'org-b')
        monkeypatch.setattr(backend_mod, 'error', lambda message: None)
        monkeypatch.setattr(backend_mod, '_SCAN_RETRY_DELAYS', (0.0, 0.0))
        attempts = []
        broken = {'org-b'}

        class _Recovering(type(store)):
            """org-b's listing fails once, then answers."""

            async def list_entries(self, prefix, *args, **kwargs):
                if prefix.startswith('orgs/org-b/') and 'org-b' in broken:
                    broken.discard('org-b')
                    attempts.append('org-b')
                    raise StorageError('org-b unavailable')
                return await super().list_entries(prefix, *args, **kwargs)

        scanning = FileDeploymentBackend(_Recovering(f'filesystem://{store._root_path}'))
        rows = await scanning.scan_builds(('queued',))

        assert sorted(r['orgId'] for r in rows) == ['org-a', 'org-b']
        assert attempts == ['org-b']

    @pytest.mark.asyncio
    async def test_the_request_path_listings_still_raise(self, store, backend):
        """publish_list and list_team are not the recovery scan: a listing failure raises there."""
        await self._queued_app(backend, 'org-b')
        down = FileDeploymentBackend(self._down_for(store, {'org-b'}, []))
        with pytest.raises(StorageError, match='org-b unavailable'):
            await down.publish_list('org-b', 'app', [AUD_PUBLIC])
        with pytest.raises(StorageError, match='org-b unavailable'):
            await down.list_team('org-b', None)

    @pytest.mark.asyncio
    async def test_concurrent_first_publishes_cannot_both_take_the_name(self, backend):
        """Two first publishes of one name race: one fixes the kind and takes v1, the other kind is refused."""
        import asyncio

        app_under_the_pipes_name = {'kind': 'app', 'appId': 'acme.proj-1', 'name': 'Brandy', 'appVersion': '1.0.0'}
        results = await asyncio.gather(
            backend.publish('org-1', 'acme.proj-1', PIPE, ACTOR),
            backend.publish('org-1', 'acme.proj-1', app_under_the_pipes_name, ACTOR),
            return_exceptions=True,
        )
        winners = [r for r in results if isinstance(r, dict)]
        refused = [r for r in results if isinstance(r, ValueError)]
        assert len(winners) == 1 and len(refused) == 1
        assert 'already a' in str(refused[0])
        assert [v['version'] for v in await backend.versions('org-1', 'acme.proj-1')] == [1]


# ============================================================================
# Names the volume cannot tell apart (a case-insensitive file system)
# ============================================================================


def _folds_case(store) -> bool:
    """Whether the store's volume holds 'A' and 'a' as one name (Windows; macOS by default)."""
    root = str(store._root_path)
    probe = os.path.join(root, 'CaseProbe')
    with open(probe, 'w', encoding='utf-8'):
        pass
    try:
        return os.path.exists(os.path.join(root, 'caseprobe'))
    finally:
        os.remove(probe)


class TestNamesTheVolumeFolds:
    """``acme.MyPipe`` and ``acme.mypipe`` are two names; on a volume that folds case they are one meta file."""

    UPPER = {**PIPE, 'project_id': 'MyPipe', 'name': 'Upper'}
    LOWER = {**PIPE, 'project_id': 'mypipe', 'name': 'Lower'}

    @pytest.fixture(autouse=True)
    def _only_where_the_volume_folds(self, store):
        if not _folds_case(store):
            pytest.skip('the volume keeps both spellings as separate files: the names do not meet')

    @staticmethod
    async def _meta_bytes(store):
        return await store.read_file('orgs/org-1/files/.deployments/acme.MyPipe/meta.json')

    @pytest.mark.asyncio
    async def test_a_deploy_under_the_other_spelling_is_refused_and_the_first_is_untouched(self, backend, store):
        """A first publish under the folded spelling is refused and stores nothing beside the first name's files."""
        await backend.publish('org-1', 'acme.MyPipe', self.UPPER, ACTOR, 'first')
        before = await self._meta_bytes(store)

        with pytest.raises(ValueError, match=r"'acme\.mypipe'.*'acme\.MyPipe'"):
            await backend.publish('org-1', 'acme.mypipe', self.LOWER, ACTOR, 'second')

        assert await self._meta_bytes(store) == before
        versions = await backend.versions('org-1', 'acme.MyPipe')
        assert [(v['version'], v['pipelineName']) for v in versions] == [(1, 'Upper')]
        # Nothing of the refused deploy was stored beside the first one's files
        files = await store.list_entries('orgs/org-1/files/.deployments/', recursive=True)
        assert sorted(os.path.basename(f.rstrip('/')) for f in files if not f.endswith('/')) == sorted(
            ['history.jsonl', 'meta.json', os.path.basename(versions[0]['artifactPath'])]
        )

    @pytest.mark.asyncio
    async def test_the_same_spelling_still_deploys(self, backend):
        """The name as it was first written keeps publishing new versions on a volume that folds case."""
        await backend.publish('org-1', 'acme.MyPipe', self.UPPER, ACTOR, 'first')
        second = await backend.publish('org-1', 'acme.MyPipe', {**self.UPPER, 'name': 'Upper 2'}, ACTOR, 'second')

        assert second['version'] == 2
        assert [v['version'] for v in await backend.versions('org-1', 'acme.MyPipe')] == [2, 1]

    @pytest.mark.asyncio
    async def test_a_publish_under_the_other_spelling_never_rewrites_the_firsts_publish_map(self, backend, store):
        """Deploy, publish_set and set_state under the folded spelling are refused with the meta unchanged."""
        await backend.publish('org-1', 'acme.MyPipe', self.UPPER, ACTOR)
        await backend.deploy('org-1', '=team/team-prod', 'acme.MyPipe', 1, ACTOR)
        before = await self._meta_bytes(store)

        with pytest.raises(ValueError, match=r"'acme\.MyPipe'"):
            await backend.deploy('org-1', '=team/team-dev', 'acme.mypipe', 1, ACTOR)
        with pytest.raises(ValueError, match=r"'acme\.MyPipe'"):
            await backend.publish_set(
                'org-1', 'pipe', 'acme.mypipe', {'type': 'team', 'id': 'team-dev'}, 1, {'name': 'Lower'}, ACTOR
            )
        with pytest.raises(ValueError, match=r"'acme\.MyPipe'"):
            await backend.set_state('org-1', '=team/team-prod', 'acme.mypipe', 'disabled', ACTOR)

        assert await self._meta_bytes(store) == before

    @pytest.mark.asyncio
    async def test_the_other_spelling_reads_as_a_name_with_no_registry(self, backend):
        """A read never serves the first name's versions, rows, history or artifact as the other spelling's."""
        await backend.publish('org-1', 'acme.MyPipe', self.UPPER, ACTOR)
        await backend.deploy('org-1', '=team/team-prod', 'acme.MyPipe', 1, ACTOR)
        team = {'type': 'team', 'id': 'team-prod'}

        assert await backend.versions('org-1', 'acme.mypipe') == []
        assert await backend.get('org-1', '=team/team-prod', 'acme.mypipe') is None
        assert await backend.publish_get('org-1', 'pipe', 'acme.mypipe', team) is None
        assert await backend.publish_of_app('org-1', 'pipe', 'acme.mypipe') == []
        assert await backend.kinds_of('org-1', ['acme.mypipe', 'acme.MyPipe']) == {'acme.MyPipe': 'pipe'}
        assert (await backend.history('org-1', 'acme.mypipe'))['rows'] == []
        assert await backend.version_entries([('org-1', 'acme.mypipe', 1)]) == {}
        with pytest.raises(StorageError, match='not in the registry'):
            await backend.artifact('org-1', 'acme.mypipe', 1)
        # The name as it was deployed reads whole
        assert (await backend.get('org-1', '=team/team-prod', 'acme.MyPipe'))['version'] == 1
        assert [row['projectId'] for row in await backend.list_team('org-1')] == ['acme.MyPipe']

    @pytest.mark.asyncio
    async def test_first_deploys_of_both_spellings_at_once_leave_one_name(self, backend):
        """Two first deploys race: one takes the name, the other is refused; neither overwrites the other's meta."""
        import asyncio

        results = await asyncio.gather(
            backend.publish('org-1', 'acme.MyPipe', self.UPPER, ACTOR),
            backend.publish('org-1', 'acme.mypipe', self.LOWER, ACTOR),
            return_exceptions=True,
        )

        winners = [r for r in results if isinstance(r, dict)]
        assert len(winners) == 1 and len([r for r in results if isinstance(r, ValueError)]) == 1
        taken = 'acme.MyPipe' if isinstance(results[0], dict) else 'acme.mypipe'
        assert [v['version'] for v in await backend.versions('org-1', taken)] == [1]


class TestAMetaStoredUnderAnotherName:
    """The collision rule on any volume: a meta at a name's path whose stored ``projectId`` is another name.

    A volume that folds case produces this file by itself; here it is written
    by hand at the lower-case path, so the rule runs on a case-sensitive
    volume too.
    """

    LOWER = {**PIPE, 'project_id': 'mypipe', 'name': 'Lower'}

    @staticmethod
    async def _plant(backend, store, stored_id: str) -> str:
        """Write a one-version meta at ``acme.mypipe``'s path whose ``projectId`` is ``stored_id``.

        The meta is a real one: published as ``acme.MyPipe`` in another
        organization, then copied to org-1's ``acme.mypipe`` path with its
        ``projectId`` and ``orgId`` set as the case calls for.

        Args:
            backend: The file deployment backend.
            store: The store under it.
            stored_id: The ``projectId`` the planted meta stores.

        Returns:
            The planted meta's path.
        """
        # Publish in org-2 so org-1 holds no ``acme.MyPipe`` directory the planted path could fold onto
        await backend.publish('org-2', 'acme.MyPipe', {**PIPE, 'project_id': 'MyPipe', 'name': 'Upper'}, ACTOR)
        meta = json.loads(await store.read_file(backend._meta_path('org-2', 'acme.MyPipe')))
        # Re-home the copy in org-1 under the stored name the case asks for
        meta['projectId'] = stored_id
        meta['orgId'] = 'org-1'
        path = backend._meta_path('org-1', 'acme.mypipe')
        await store.write_file(path, json.dumps(meta))
        return path

    @pytest.mark.asyncio
    async def test_reads_answer_as_for_an_absent_pipe(self, backend, store):
        """Every read of ``acme.mypipe`` answers as for a name with no registry when the meta is ``acme.MyPipe``'s."""
        await self._plant(backend, store, 'acme.MyPipe')

        assert await backend.versions('org-1', 'acme.mypipe') == []
        assert (await backend.history('org-1', 'acme.mypipe'))['rows'] == []
        assert await backend.version_entries([('org-1', 'acme.mypipe', 1)]) == {}
        with pytest.raises(StorageError, match='not in the registry'):
            await backend.artifact('org-1', 'acme.mypipe', 1)

    @pytest.mark.asyncio
    async def test_a_mutating_verb_is_refused_and_the_meta_is_unchanged(self, backend, store):
        """A publish under ``acme.mypipe`` raises the collision ValueError and leaves the meta byte-for-byte."""
        path = await self._plant(backend, store, 'acme.MyPipe')
        before = await store.read_file(path)

        with pytest.raises(ValueError, match=r"'acme\.mypipe' cannot be told apart from 'acme\.MyPipe'"):
            await backend.publish('org-1', 'acme.mypipe', self.LOWER, ACTOR, 'second')

        assert await store.read_file(path) == before

    @pytest.mark.asyncio
    async def test_the_same_meta_stored_under_this_name_reads_and_publishes(self, backend, store):
        """The refusal follows the stored ``projectId`` alone: the same meta stored as ``acme.mypipe`` is its own."""
        await self._plant(backend, store, 'acme.mypipe')

        assert [v['version'] for v in await backend.versions('org-1', 'acme.mypipe')] == [1]
        assert (await backend.publish('org-1', 'acme.mypipe', self.LOWER, ACTOR))['version'] == 2

    @pytest.mark.asyncio
    async def test_a_meta_with_no_stored_name_is_this_names(self, backend, store):
        """A meta written before ``projectId`` was stored belongs to the name whose path holds it."""
        path = await self._plant(backend, store, 'acme.mypipe')
        # Drop the field as a meta written before it existed lacks it
        meta = json.loads(await store.read_file(path))
        del meta['projectId']
        await store.write_file(path, json.dumps(meta))

        assert [v['version'] for v in await backend.versions('org-1', 'acme.mypipe')] == [1]


# ============================================================================
# set_build: the build worker's owner check, inside the write
# ============================================================================


def _claim(worker: str, read: dict, lease: float = 300.0) -> dict:
    """A claim's precondition: the row ``worker`` read, and the lease another worker's hold lasts."""
    return {'claim': {'workerId': worker, 'leaseSeconds': lease, 'read': build_fingerprint(read)}}


def _job(worker: str, started_at: float) -> dict:
    """A running job's precondition: the row still carries it as its owner."""
    return {'owner': {'workerId': worker, 'startedAt': started_at}}


def _building(worker: str, started_at: float, heartbeat: float, attempt: int = 1) -> dict:
    return {
        'status': 'building',
        'attempt': attempt,
        'startedAt': started_at,
        'phase': 'materialize',
        'owner': {'host': 'h', 'pid': 1, 'workerId': worker, 'heartbeatAt': heartbeat},
    }


class TestSetBuildOwnerCheck:
    """``set_build`` checks the build worker's ``expect`` against the row it reads again in the CAS cycle."""

    async def _row(self, backend) -> dict:
        rows = await backend.versions('org-1', 'acme.brandy')
        return rows[0]['metadata']['build']

    @pytest.mark.asyncio
    async def test_two_claims_from_one_queued_read_land_once(self, backend):
        """Both workers read the row ``queued``: the first claim lands, the second is refused, not landed too."""
        import time

        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        await backend.set_build('org-1', 'acme.brandy', 1, {'status': 'queued', 'attempt': 0})
        queued = await self._row(backend)
        now = time.time()

        await backend.set_build('org-1', 'acme.brandy', 1, _building('a', now, now), expect=_claim('a', queued))
        with pytest.raises(BuildWriteRefused, match='another worker holds the build lease'):
            await backend.set_build('org-1', 'acme.brandy', 1, _building('b', now, now), expect=_claim('b', queued))
        assert (await self._row(backend))['owner']['workerId'] == 'a'

    @pytest.mark.asyncio
    async def test_a_claim_takes_a_lapsed_lease_or_the_row_it_judged_but_never_a_finished_build(self, backend):
        import time

        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        now = time.time()
        # Another worker's lease ran out: the claim lands even though the row is not the one read
        await backend.set_build('org-1', 'acme.brandy', 1, _building('a', now - 400, now - 400))
        await backend.set_build('org-1', 'acme.brandy', 1, _building('b', now, now, 2), expect=_claim('b', {}))
        # A fresh lease of a worker judged gone (a same-host owner whose process ended): the row is still the
        # one read, so the claim lands
        judged = await self._row(backend)
        await backend.set_build('org-1', 'acme.brandy', 1, _building('c', now, now, 2), expect=_claim('c', judged))
        assert (await self._row(backend))['owner']['workerId'] == 'c'
        # The build finished since the row was read: never taken back to building
        await backend.set_build('org-1', 'acme.brandy', 1, {'status': 'ok', 'attempt': 2}, expect=_job('c', now))
        with pytest.raises(BuildWriteRefused, match='finished'):
            await backend.set_build('org-1', 'acme.brandy', 1, _building('d', now, now, 3), expect=_claim('d', judged))
        assert (await self._row(backend))['status'] == 'ok'

    @pytest.mark.asyncio
    async def test_a_jobs_write_lands_only_while_the_row_carries_it(self, backend):
        """A heartbeat or outcome of a job whose row another worker took is refused; the new owner's row stays."""
        import time

        await backend.publish('org-1', 'acme.brandy', APP, ACTOR)
        now = time.time()
        await backend.set_build('org-1', 'acme.brandy', 1, _building('a', now, now))
        await backend.set_build('org-1', 'acme.brandy', 1, _building('a', now, now + 1), expect=_job('a', now))
        taken = _building('b', now + 5, now + 5, 2)
        await backend.set_build('org-1', 'acme.brandy', 1, taken)

        for late in (_building('a', now, now + 6), {'status': 'ok', 'attempt': 1, 'startedAt': now}):
            with pytest.raises(BuildWriteRefused, match='no longer carries this job'):
                await backend.set_build('org-1', 'acme.brandy', 1, late, expect=_job('a', now))
        # The same worker's earlier claim of the row is not this job either
        with pytest.raises(BuildWriteRefused):
            await backend.set_build('org-1', 'acme.brandy', 1, _building('b', now, now + 6), expect=_job('b', now))
        assert await self._row(backend) == taken
        # A writer that is not the build worker (the deploy receipt, the seeds) names no precondition
        await backend.set_build('org-1', 'acme.brandy', 1, {'status': 'queued', 'attempt': 0})
        assert (await self._row(backend))['status'] == 'queued'


@pytest.mark.asyncio
async def test_meta_json_stays_bounded_across_publish_delete_cycles_and_migrates_legacy(tmp_path):
    """R01-C07-02-b3: history appends to sibling history.jsonl so meta.json stays O(1) across churn."""
    from ai.account.store_providers.filesystem.filesystem import FilesystemStore

    store = FilesystemStore(f'filesystem://{tmp_path}')
    backend = FileDeploymentBackend(store)
    pipe = {
        'schema': 2,
        'project_id': 'churn',
        'name': 'Churn',
        'source': 'w1',
        'components': [
            {'id': 'w1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source', 'type': 'rocketride.webhook'}}
        ],
    }

    meta_path = tmp_path / 'orgs' / 'org-1' / 'files' / '.deployments' / 'acme.churn' / 'meta.json'
    first_size = None
    for i in range(1, 21):
        entry = await backend.publish('org-1', 'acme.churn', pipe, ACTOR, f'c{i}')
        await backend.delete_version('org-1', 'acme.churn', entry['version'], ACTOR)
        if i == 1:
            first_size = meta_path.stat().st_size

    last_size = meta_path.stat().st_size
    assert first_size is not None and last_size < first_size * 2
    assert 'history' not in json.loads(meta_path.read_text())
    hist = await backend.history('org-1', 'acme.churn', None, {'page_size': 100})
    assert hist['total'] == 40
    assert [r['seq'] for r in hist['rows']] == list(range(39, -1, -1))

    # Legacy inline meta['history'] stays in meta.json across mutations so a rollback to a previous binary
    # still sees the pre-upgrade trail, while only the new rows append to history.jsonl without duplicating.
    legacy_row = {'at': 1.0, 'action': 'publish', 'teamId': '', 'version': 1, 'actor': ACTOR}
    legacy_path = 'orgs/org-1/files/.deployments/acme.legacy/meta.json'
    await store.write_file(
        legacy_path,
        json.dumps(
            {
                'projectId': 'acme.legacy',
                'orgId': 'org-1',
                'kind': 'pipe',
                'versions': [],
                'publishes': {},
                'history': [legacy_row],
            }
        ),
    )
    assert (await backend.history('org-1', 'acme.legacy'))['total'] == 1
    await backend.history_append('org-1', 'acme.legacy', 'reply', ACTOR, version=1, data={'body': 'hi'})
    after = await backend.history('org-1', 'acme.legacy')
    assert [r['action'] for r in after['rows']] == ['reply', 'publish']
    raw_meta = json.loads(await store.read_file(legacy_path))
    assert raw_meta['history'] == [legacy_row]
    assert 'pendingHistory' not in raw_meta
    log_rows = await backend._read_history_log('org-1', 'acme.legacy')
    assert [r['action'] for r in log_rows] == ['reply']


@pytest.mark.asyncio
async def test_delete_version_and_legacy_migration_recover_when_history_append_fails(tmp_path):
    """Unwritable history.jsonl preserves pending audit rows and delete-retry records until flushed."""
    from ai.account.store import StorageError
    from ai.account.store_providers.filesystem.filesystem import FilesystemStore

    store = FilesystemStore(f'filesystem://{tmp_path}')
    backend = FileDeploymentBackend(store)
    pipe = {
        'schema': 2,
        'project_id': 'recover',
        'name': 'Recover',
        'source': 'w1',
        'components': [
            {'id': 'w1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source', 'type': 'rocketride.webhook'}}
        ],
    }

    entry = await backend.publish('org-1', 'acme.recover', pipe, ACTOR, 'v1')
    artifact_file = entry['artifactPath']
    assert (tmp_path / artifact_file).exists()

    # Plant a legacy inline row alongside the published version to verify legacy preservation too
    meta_rel = backend._meta_path('org-1', 'acme.recover')
    meta_obj = json.loads(await store.read_file(meta_rel))
    meta_obj['history'] = [{'at': 0.5, 'action': 'legacy_note', 'teamId': '', 'version': 1, 'actor': ACTOR}]
    await store.write_file(meta_rel, json.dumps(meta_obj))

    # Fail history.jsonl append during delete_version
    real_append = store.append_file
    fail_append = True

    async def flaky_append(path: str, content: str) -> None:
        if fail_append and path.endswith('history.jsonl'):
            raise StorageError('history.jsonl read-only')
        await real_append(path, content)

    store.append_file = flaky_append  # type: ignore[method-assign]

    # delete_version still returns and removes the artifact after meta.json commits;
    # pendingHistory preserves the delete row while legacy inline history stays in meta.json.
    deleted = await backend.delete_version('org-1', 'acme.recover', 1, ACTOR)
    assert deleted['deleted'] is True
    assert not (tmp_path / artifact_file).exists()
    meta_during = json.loads(await store.read_file(meta_rel))
    assert meta_during.get('pendingHistory')
    assert [r['action'] for r in meta_during.get('history', [])] == ['legacy_note']
    hist_during_outage = await backend.history('org-1', 'acme.recover', None, {'page_size': 20})
    assert [r['action'] for r in hist_during_outage['rows']] == ['delete', 'publish', 'legacy_note']

    # Once history.jsonl recovers, retrying delete_version is idempotent and flushes pendingHistory
    fail_append = False
    retried = await backend.delete_version('org-1', 'acme.recover', 1, ACTOR)
    assert retried['deleted'] is True
    hist_after = await backend.history('org-1', 'acme.recover', None, {'page_size': 20})
    assert [r['action'] for r in hist_after['rows']] == ['delete', 'publish', 'legacy_note']
    meta_after = json.loads(await store.read_file(meta_rel))
    assert 'pendingHistory' not in meta_after
    assert [r['action'] for r in meta_after.get('history', [])] == ['legacy_note']


@pytest.mark.asyncio
async def test_publish_returns_committed_entry_when_history_flush_fails(tmp_path):
    """A history.jsonl flush error after meta.json commit still returns the committed entry for content/compensation."""
    from ai.account.store import StorageError
    from ai.account.store_providers.filesystem.filesystem import FilesystemStore

    store = FilesystemStore(f'filesystem://{tmp_path}')
    backend = FileDeploymentBackend(store)
    pipe = {
        'schema': 2,
        'project_id': 'pub-flush',
        'name': 'Publish Flush',
        'source': 'w1',
        'components': [
            {'id': 'w1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source', 'type': 'rocketride.webhook'}}
        ],
    }

    real_append = store.append_file
    fail_append = True

    async def flaky_append(path: str, content: str) -> None:
        if fail_append and path.endswith('history.jsonl'):
            raise StorageError('history.jsonl unavailable')
        await real_append(path, content)

    store.append_file = flaky_append  # type: ignore[method-assign]

    entry = await backend.publish('org-1', 'acme.pub-flush', pipe, ACTOR, 'v1')
    assert entry['version'] == 1
    assert entry['artifactPath']
    meta_rel = backend._meta_path('org-1', 'acme.pub-flush')
    assert json.loads(await store.read_file(meta_rel)).get('pendingHistory')
    hist_during = await backend.history('org-1', 'acme.pub-flush', None, {'page_size': 20})
    assert [r['action'] for r in hist_during['rows']] == ['publish']

    # Caller can still compensate (mark failed) and recovery flushes pendingHistory once history.jsonl returns
    fail_append = False
    await backend.set_artifact_state('org-1', 'acme.pub-flush', entry['version'], 'failed', ACTOR)
    assert 'pendingHistory' not in json.loads(await store.read_file(meta_rel))
    hist_after = await backend.history('org-1', 'acme.pub-flush', None, {'page_size': 20})
    assert len(hist_after['rows']) == 2
    assert hist_after['rows'][1]['action'] == 'publish'


@pytest.mark.asyncio
async def test_history_flush_delimits_incomplete_json_tail_before_clearing_pending(tmp_path):
    """Retrying pending history after a torn JSON tail starts new rows on a fresh line so rows stay readable."""
    from ai.account.store_providers.filesystem.filesystem import FilesystemStore

    store = FilesystemStore(f'filesystem://{tmp_path}')
    backend = FileDeploymentBackend(store)
    pipe = {
        'schema': 2,
        'project_id': 'torn-tail',
        'name': 'Torn Tail',
        'source': 'w1',
        'components': [
            {'id': 'w1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source', 'type': 'rocketride.webhook'}}
        ],
    }

    await backend.publish('org-1', 'acme.torn-tail', pipe, ACTOR, 'v1')
    history_rel = backend._history_path('org-1', 'acme.torn-tail')
    meta_rel = backend._meta_path('org-1', 'acme.torn-tail')

    # Simulate a partial/torn JSON fragment left by a crashed append while the batch remains in pendingHistory
    existing_log = await store.read_file(history_rel)
    await store.write_file(history_rel, existing_log + '{"action":"delet')
    meta_obj = json.loads(await store.read_file(meta_rel))
    meta_obj['pendingHistory'] = [
        {
            'id': 'torn-batch',
            'rows': [
                {'at': 2.0, 'action': 'delete', 'teamId': '', 'version': 1, 'actor': ACTOR, 'data': {'sha256': 'abc'}}
            ],
        }
    ]
    await store.write_file(meta_rel, json.dumps(meta_obj))

    # Next mutation flushes the pending batch over the torn tail without fusing lines
    await backend.publish('org-1', 'acme.torn-tail', pipe, ACTOR, 'v2')
    assert 'pendingHistory' not in json.loads(await store.read_file(meta_rel))
    hist = await backend.history('org-1', 'acme.torn-tail', None, {'page_size': 20})
    assert [r['action'] for r in hist['rows']] == ['publish', 'delete', 'publish']


@pytest.mark.asyncio
async def test_history_flush_terminates_logged_tail_before_clearing_pending(tmp_path):
    """A pending batch already in the log on an unterminated last line gets its newline before it is cleared."""
    store = FilesystemStore(f'filesystem://{tmp_path}')
    backend = FileDeploymentBackend(store)
    history_rel = backend._history_path('org-1', 'acme.tail')
    meta_rel = backend._meta_path('org-1', 'acme.tail')
    logged = {'at': 1.0, 'action': 'delete', 'teamId': '', 'version': 1, 'actor': ACTOR}
    # A failed append wrote the whole row but not its newline; the batch is still pending in meta.json
    await store.write_file(history_rel, json.dumps({**logged, '_batch': 'b1:0'}, separators=(',', ':')))
    await store.write_file(
        meta_rel, json.dumps({'projectId': 'acme.tail', 'pendingHistory': [{'id': 'b1', 'rows': [logged]}]})
    )

    await backend._flush_pending_history('org-1', 'acme.tail', [{'id': 'b1', 'rows': [logged]}], had_prior=True)

    assert (await store.read_file(history_rel)).endswith('\n')
    assert 'pendingHistory' not in json.loads(await store.read_file(meta_rel))
    # The next batch is appended with no read of the tail, and both rows stay readable
    await backend._append_history('org-1', 'acme.tail', [{'at': 2.0, 'action': 'publish', 'teamId': '', 'version': 2}])
    rows = await backend._read_history_log('org-1', 'acme.tail')
    assert [r['action'] for r in rows] == ['delete', 'publish']


class _NoAppendStore(MemoryStore):
    """A MemoryStore with no ``append_file``, as S3 and Azure have none: history appends take the conditional path."""

    @property
    def append_file(self):  # type: ignore[override]
        """Absent, so ``hasattr(store, 'append_file')`` is False."""
        raise AttributeError('append_file')


@pytest.mark.asyncio
@pytest.mark.parametrize('log_exists', [False, True])
async def test_history_append_without_append_file_keeps_concurrent_writers_rows(log_exists):
    """Two replicas that read the same history.jsonl and then append both keep their rows (no blind overwrite)."""
    import asyncio

    store = _NoAppendStore()
    assert not hasattr(store, 'append_file')
    backend = FileDeploymentBackend(store)
    path = backend._history_path('org-1', 'acme.race')
    if log_exists:
        await store.write_file(path, json.dumps({'at': 0.0, 'action': 'publish', '_batch': 'b0:0'}) + '\n')

    # Both writers read the log before either writes, the interleaving an unconditional write loses a row in
    real_read = store.read_file_with_metadata
    both_read = asyncio.Event()
    reads = 0

    async def read_together(filename):
        nonlocal reads
        try:
            return await real_read(filename)
        finally:
            reads += 1
            if reads == 2:
                both_read.set()
            if reads <= 2:
                await both_read.wait()

    store.read_file_with_metadata = read_together  # type: ignore[method-assign]
    await asyncio.gather(
        backend._append_history('org-1', 'acme.race', [{'at': 1.0, 'action': 'publish', '_batch': 'b1:0'}]),
        backend._append_history('org-1', 'acme.race', [{'at': 2.0, 'action': 'delete', '_batch': 'b2:0'}]),
    )

    rows = await backend._read_history_log('org-1', 'acme.race')
    expected = {1.0, 2.0} | ({0.0} if log_exists else set())
    assert {r['at'] for r in rows} == expected
    assert reads >= 3  # the writer that lost the race read the log again before it wrote


@pytest.mark.asyncio
async def test_history_append_without_append_file_gives_up_after_bounded_contention():
    """A conditional append that loses every race raises, so the caller leaves the rows in pendingHistory."""
    from ai.account.store import VersionMismatchError

    store = _NoAppendStore()
    backend = FileDeploymentBackend(store)
    path = backend._history_path('org-1', 'acme.busy')
    await store.write_file(path, '{"at":0.0}\n')
    attempts = 0

    async def always_stale(filename, data, expected_version):
        nonlocal attempts
        attempts += 1
        raise VersionMismatchError(filename=filename, expected_version=expected_version)

    store.write_object_if_version = always_stale  # type: ignore[method-assign]
    with pytest.raises(StorageError, match='contention'):
        await backend._append_history('org-1', 'acme.busy', [{'at': 1.0}])
    assert attempts > 1
    assert await store.read_file(path) == '{"at":0.0}\n'


class TestFailIncompleteDeploys:
    """Startup recovery of pipe/node/app versions stranded ``'private'`` by a killed OSS deploy."""

    @pytest.mark.asyncio
    async def test_fails_private_deploys_and_deletes_partial_content(self, backend, store, monkeypatch):
        import ai.account.deployment_backend as db_mod

        monkeypatch.setattr(db_mod, '_LEASELESS_RECOVERY_AGE', 0.0)
        pipe_v1 = await backend.publish('local', 'rocketride.proj-1', PIPE, ACTOR)
        pipe_v2 = await backend.publish('local', 'rocketride.proj-1', PIPE, ACTOR)
        await backend.set_artifact_state('local', 'rocketride.proj-1', pipe_v2['version'], 'ready', ACTOR)
        pipe_v3 = await backend.publish('local', 'rocketride.proj-1', PIPE, ACTOR)
        meta_path = backend._meta_path('local', 'rocketride.proj-1')
        meta = json.loads(await store.read_file(meta_path))
        del next(v for v in meta['versions'] if v['version'] == pipe_v3['version'])['state']
        await store.write_file(meta_path, json.dumps(meta))

        node_v1 = await backend.publish(
            'local', 'rocketride.n', {'kind': 'node', 'nodeId': 'rocketride.n', 'module': 'n'}, ACTOR
        )
        app_v1 = await backend.publish(
            'local',
            'rocketride.a',
            {'kind': 'app', 'id': 'a'},
            ACTOR,
            metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
        )

        partial_pipe = f'{artifact_content_dir(pipe_v1["artifactPath"])}/store/README.md'
        partial_node = f'{artifact_content_dir(node_v1["artifactPath"])}/pkg.rrnode'
        partial_app = f'{artifact_content_dir(app_v1["artifactPath"])}/source/a/src/f0.ts'
        partial_app_tmp = f'{artifact_content_dir(app_v1["artifactPath"])}/source/a/src/.rr-create-abc.new'
        await store.write_file(partial_pipe, '# partial')
        await store.write_file(partial_node, 'bytes')
        await store.write_file(partial_app, 'export const x = 1;')
        await store.write_file(partial_app_tmp, 'tmp')

        assert await backend.fail_incomplete_deploys('local', ACTOR) == 3
        assert await backend.fail_incomplete_deploys('local', ACTOR) == 0

        pipe_states = {v['version']: v.get('state') for v in await backend.versions('local', 'rocketride.proj-1')}
        assert pipe_states == {1: 'failed', 2: 'ready', 3: None}
        assert (await backend.versions('local', 'rocketride.n'))[0]['state'] == 'failed'
        app_entry = (await backend.versions('local', 'rocketride.a'))[0]
        assert app_entry['state'] == 'failed'
        assert app_entry['metadata']['build']['status'] == 'failed'
        assert await backend.scan_builds(('queued', 'building')) == []
        for path in (partial_pipe, partial_node, partial_app, partial_app_tmp):
            with pytest.raises(StorageNotFoundError):
                await store.read_file(path)

    @pytest.mark.asyncio
    async def test_preserves_withdrawn_private_version(self, backend, store, monkeypatch):
        import ai.account.deployment_backend as db_mod

        monkeypatch.setattr(db_mod, '_LEASELESS_RECOVERY_AGE', 0.0)
        pipe_v1 = await backend.publish('local', 'rocketride.proj-1', PIPE, ACTOR)
        pipe_v2 = await backend.publish('local', 'rocketride.proj-1', PIPE, ACTOR)
        meta_path = backend._meta_path('local', 'rocketride.proj-1')
        meta = json.loads(await store.read_file(meta_path))
        del next(v for v in meta['versions'] if v['version'] == pipe_v1['version'])['state']
        await store.write_file(meta_path, json.dumps(meta))

        await backend.set_artifact_state('local', 'rocketride.proj-1', pipe_v1['version'], 'submit', ACTOR)
        await backend.set_artifact_state('local', 'rocketride.proj-1', pipe_v1['version'], 'private', ACTOR)
        kept = f'{artifact_content_dir(pipe_v1["artifactPath"])}/store/README.md'
        await store.write_file(kept, '# kept')

        assert await backend.fail_incomplete_deploys('local', ACTOR) == 1
        states = {v['version']: v.get('state') for v in await backend.versions('local', 'rocketride.proj-1')}
        assert states == {pipe_v1['version']: 'private', pipe_v2['version']: 'failed'}
        assert await store.read_file(kept) == '# kept'

    @pytest.mark.asyncio
    async def test_scan_builds_skips_failed_app_with_queued_build(self, backend):
        app_v1 = await backend.publish(
            'local',
            'rocketride.dead',
            {'kind': 'app', 'id': 'dead'},
            ACTOR,
            metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
        )
        await backend.set_artifact_state('local', 'rocketride.dead', app_v1['version'], 'failed', ACTOR)
        assert await backend.scan_builds(('queued', 'building')) == []

    @pytest.mark.asyncio
    async def test_fail_incomplete_deploys_keeps_private_when_atomic_write_fails(self, backend, monkeypatch):
        import ai.account.deployment_backend as db_mod

        monkeypatch.setattr(db_mod, '_LEASELESS_RECOVERY_AGE', 0.0)
        await backend.publish(
            'local',
            'rocketride.retry',
            {'kind': 'app', 'id': 'retry'},
            ACTOR,
            metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
        )
        real_mutate = backend._mutate_meta
        failed_once = False

        async def flaky_mutate(*args, **kwargs):
            nonlocal failed_once
            if not failed_once:
                failed_once = True
                raise StorageError('boom')
            return await real_mutate(*args, **kwargs)

        monkeypatch.setattr(backend, '_mutate_meta', flaky_mutate)
        assert await backend.fail_incomplete_deploys('local', ACTOR) == 0
        entry = (await backend.versions('local', 'rocketride.retry'))[0]
        assert entry['state'] == 'private'
        assert entry['metadata']['build']['status'] == 'queued'

        assert await backend.fail_incomplete_deploys('local', ACTOR) == 1
        entry = (await backend.versions('local', 'rocketride.retry'))[0]
        assert entry['state'] == 'failed'
        assert entry['metadata']['build']['status'] == 'failed'

    @pytest.mark.asyncio
    async def test_fail_incomplete_deploys_skips_active_peer_upload_lease_and_recovers_expired(self, backend, store):
        from ai.account.deployment_backend import _upload_lease_path, upload_lease

        peer_backend = FileDeploymentBackend(store)
        async with upload_lease('local', store=store, ttl=30.0) as lease_id:
            assert lease_id is not None
            entry = await backend.publish(
                'local',
                'rocketride.live',
                {'kind': 'app', 'id': 'live'},
                ACTOR,
                metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
            )
            content_file = f'{artifact_content_dir(entry["artifactPath"])}/source/live/index.ts'
            await store.write_file(content_file, 'export const live = true;')

            # Peer replica starting during a rolling update sees the active lease and leaves the upload intact.
            assert await peer_backend.fail_incomplete_deploys('local', ACTOR) == 0
            current = (await backend.versions('local', 'rocketride.live'))[0]
            assert current['state'] == 'private'
            assert current['metadata']['build']['status'] == 'queued'
            assert await store.read_file(content_file) == 'export const live = true;'

            # Promote inside the lease; lease file is removed on exit and uploadLeaseId cleared on ready.
            await backend.set_artifact_state('local', 'rocketride.live', entry['version'], 'ready', ACTOR)

        promoted = (await backend.versions('local', 'rocketride.live'))[0]
        assert promoted['state'] == 'ready'
        assert 'uploadLeaseId' not in promoted
        with pytest.raises(StorageNotFoundError):
            await store.read_file(_upload_lease_path('local', lease_id))

        # A crashed replica leaves a 'private' entry whose lease expired: peer startup recovers it and cleans the lease.
        expired_lease_id = 'deadpeerlease1234'
        expired_lease_path = _upload_lease_path('local', expired_lease_id)
        await store.write_file(expired_lease_path, json.dumps({'expiresAt': 1.0}))
        crashed = await backend.publish(
            'local',
            'rocketride.crashed',
            {'kind': 'app', 'id': 'crashed'},
            ACTOR,
            metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
        )
        meta_path = backend._meta_path('local', 'rocketride.crashed')
        meta = json.loads(await store.read_file(meta_path))
        meta['versions'][0]['uploadLeaseId'] = expired_lease_id
        await store.write_file(meta_path, json.dumps(meta))
        crashed_file = f'{artifact_content_dir(crashed["artifactPath"])}/source/crashed/index.ts'
        await store.write_file(crashed_file, 'partial')

        assert await peer_backend.fail_incomplete_deploys('local', ACTOR) == 1
        recovered = (await backend.versions('local', 'rocketride.crashed'))[0]
        assert recovered['state'] == 'failed'
        assert recovered['metadata']['build']['status'] == 'failed'
        assert 'uploadLeaseId' not in recovered
        with pytest.raises(StorageNotFoundError):
            await store.read_file(crashed_file)
        with pytest.raises(StorageNotFoundError):
            await store.read_file(expired_lease_path)

    async def _crashed_upload(self, backend, store, name, lease_expires_at):
        """A 'private' app row whose upload died, holding a lease file that expires at ``lease_expires_at``."""
        from ai.account.deployment_backend import _upload_lease_path

        lease_id = f'lease{name.replace(".", "")}'
        await store.write_file(_upload_lease_path('local', lease_id), json.dumps({'expiresAt': lease_expires_at}))
        entry = await backend.publish(
            'local',
            name,
            {'kind': 'app', 'id': name.rsplit('.', 1)[-1]},
            ACTOR,
            metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
        )
        meta_path = backend._meta_path('local', name)
        meta = json.loads(await store.read_file(meta_path))
        meta['versions'][0]['uploadLeaseId'] = lease_id
        await store.write_file(meta_path, json.dumps(meta))
        content = f'{artifact_content_dir(entry["artifactPath"])}/source/index.ts'
        await store.write_file(content, 'partial')
        return content

    @pytest.mark.asyncio
    async def test_a_failed_content_cleanup_is_retried_by_the_next_pass(self, backend, store, monkeypatch):
        """The version fails at once; its partial content, which could not be removed, is removed by a later pass."""
        content = await self._crashed_upload(backend, store, 'rocketride.dirty', 1.0)
        real_delete_tree = store.delete_tree

        async def failing_delete_tree(path):
            raise StorageError('store is down')

        monkeypatch.setattr(store, 'delete_tree', failing_delete_tree)
        assert await backend.fail_incomplete_deploys('local', ACTOR) == 1
        row = (await backend.versions('local', 'rocketride.dirty'))[0]
        assert row['state'] == 'failed' and row.get('cleanupPending') is True
        assert await store.read_file(content) == 'partial'
        assert backend.recovery_recheck_at is not None

        monkeypatch.setattr(store, 'delete_tree', real_delete_tree)
        # The pass the recheck asked for, once its back-off ran out
        clock = backend.recovery_recheck_at + 1
        monkeypatch.setattr(deployment_backend.time, 'time', lambda: clock)
        assert await backend.fail_incomplete_deploys('local', ACTOR) == 0
        with pytest.raises(StorageNotFoundError):
            await store.read_file(content)
        row = (await backend.versions('local', 'rocketride.dirty'))[0]
        assert row['state'] == 'failed' and 'cleanupPending' not in row
        assert backend.recovery_recheck_at is None

    @pytest.mark.asyncio
    async def test_a_cleanup_that_keeps_failing_backs_off_to_an_hour(self, backend, store, monkeypatch):
        """Each failed cleanup doubles the wait before the next try, from the lease's 60 s up to an hour."""
        from ai.account.deployment_backend import _CLEANUP_RETRY_MAX, _UPLOAD_LEASE_TTL

        await self._crashed_upload(backend, store, 'rocketride.stuck', 1.0)
        tries = []

        async def failing_delete_tree(path):
            tries.append(path)
            raise StorageError('read-only folder')

        monkeypatch.setattr(store, 'delete_tree', failing_delete_tree)
        clock = [time.time()]
        monkeypatch.setattr(deployment_backend.time, 'time', lambda: clock[0])

        waits = []
        await backend.fail_incomplete_deploys('local', ACTOR)
        waits.append(backend.recovery_recheck_at - clock[0])
        for _ in range(8):
            # A pass before the wait ran out does not try again, and keeps the same recheck
            due = backend.recovery_recheck_at
            clock[0] = due - 1
            before = len(tries)
            await backend.fail_incomplete_deploys('local', ACTOR)
            assert len(tries) == before and backend.recovery_recheck_at == due
            # The pass at the recheck tries, fails, and waits twice as long
            clock[0] = due
            await backend.fail_incomplete_deploys('local', ACTOR)
            assert len(tries) == before + 1
            waits.append(backend.recovery_recheck_at - clock[0])
        expected = [min(_UPLOAD_LEASE_TTL * 2**n, _CLEANUP_RETRY_MAX) for n in range(9)]
        assert waits == pytest.approx(expected)
        assert waits[0] == pytest.approx(60.0) and waits[-1] == pytest.approx(3600.0)

    @pytest.mark.asyncio
    async def test_a_live_upload_lease_is_still_rechecked_every_lease_ttl(self, backend, store, monkeypatch):
        """The back-off is for cleanups only: a skipped live lease is looked at again one lease TTL later."""
        from ai.account.deployment_backend import _UPLOAD_LEASE_TTL

        clock = [time.time()]
        monkeypatch.setattr(deployment_backend.time, 'time', lambda: clock[0])
        await self._crashed_upload(backend, store, 'rocketride.live', clock[0] + 10 * _UPLOAD_LEASE_TTL)
        for _ in range(3):
            assert await backend.fail_incomplete_deploys('local', ACTOR) == 0
            assert backend.recovery_recheck_at - clock[0] == pytest.approx(_UPLOAD_LEASE_TTL)
            clock[0] = backend.recovery_recheck_at

    @pytest.mark.asyncio
    async def test_a_skipped_live_lease_gets_a_later_pass_that_fails_it_once_it_lapses(
        self, backend, store, monkeypatch
    ):
        """An upload whose process died inside its lease is skipped at start and failed by the later pass."""
        import ai.account.deployment_backend as db_mod
        import ai.account.oss as oss_mod
        from ai.account.oss import Account

        # The lease is judged on a clock the test moves, not the wall clock: on a slow runner the setup
        # alone outlived a 0.3 s wall-clock lease, so the start-up pass already failed the row
        clock = [time.time()]
        monkeypatch.setattr(db_mod.time, 'time', lambda: clock[0])
        monkeypatch.setattr(db_mod, '_UPLOAD_LEASE_TTL', 0.3)
        monkeypatch.setattr(oss_mod, '_RECOVERY_RECHECK_MARGIN', 0.05)
        lease_expires_at = clock[0] + 0.3
        content = await self._crashed_upload(backend, store, 'rocketride.killed', lease_expires_at)
        account = Account.__new__(Account)
        account._deployments_backend = backend

        # The start-up pass runs inside the lease: the row is skipped and a later pass is scheduled
        await account._recover_incomplete_deploys()
        assert (await backend.versions('local', 'rocketride.killed'))[0]['state'] == 'private'
        assert backend.recovery_recheck_at == pytest.approx(lease_expires_at)
        assert account._recovery_recheck_task is not None

        # The lease lapses (the process that held it died); the scheduled pass alone fails the row
        clock[0] = lease_expires_at
        await asyncio.wait_for(account._recovery_recheck_task, 5)
        assert (await backend.versions('local', 'rocketride.killed'))[0]['state'] == 'failed'
        with pytest.raises(StorageNotFoundError):
            await store.read_file(content)
        assert account._recovery_recheck_task is None

    @pytest.mark.asyncio
    async def test_fail_incomplete_deploys_skips_recent_leaseless_row_and_recovers_old(self, backend, store):
        """A leaseless private row from an older replica stays private while recent and fails once clearly old."""
        import time

        entry = await backend.publish('local', 'rocketride.proj-1', PIPE, ACTOR)
        content_file = f'{artifact_content_dir(entry["artifactPath"])}/store/README.md'
        await store.write_file(content_file, '# uploading from pre-lease replica')

        meta_path = backend._meta_path('local', 'rocketride.proj-1')
        meta = json.loads(await store.read_file(meta_path))
        meta['versions'][0].pop('uploadLeaseId', None)
        meta['versions'][0]['publishedAt'] = time.time() - 5.0
        await store.write_file(meta_path, json.dumps(meta))

        assert await backend.fail_incomplete_deploys('local', ACTOR) == 0
        current = (await backend.versions('local', 'rocketride.proj-1'))[0]
        assert current['state'] == 'private'
        assert await store.read_file(content_file) == '# uploading from pre-lease replica'

        # Once publishedAt is older than _LEASELESS_RECOVERY_AGE (two hours ago), recovery fails it and cleans content.
        meta = json.loads(await store.read_file(meta_path))
        meta['versions'][0]['publishedAt'] = time.time() - 7200.0
        await store.write_file(meta_path, json.dumps(meta))

        assert await backend.fail_incomplete_deploys('local', ACTOR) == 1
        recovered = (await backend.versions('local', 'rocketride.proj-1'))[0]
        assert recovered['state'] == 'failed'
        with pytest.raises(StorageNotFoundError):
            await store.read_file(content_file)

    @pytest.mark.asyncio
    async def test_fail_incomplete_deploys_does_not_overwrite_concurrently_promoted_ok_build(
        self, backend, store, monkeypatch
    ):
        """If a peer promotes and builds an app after recovery's scan read, recovery must not clobber build.status."""
        import ai.account.deployment_backend as db_mod

        monkeypatch.setattr(db_mod, '_LEASELESS_RECOVERY_AGE', 0.0)
        app = await backend.publish(
            'local',
            'rocketride.raced',
            {'kind': 'app', 'id': 'raced'},
            ACTOR,
            metadata={'build': {'status': 'queued', 'queuedAt': 1.0, 'attempt': 0}},
        )
        content_file = f'{artifact_content_dir(app["artifactPath"])}/dist/index.js'
        await store.write_file(content_file, 'built')

        peer_backend = FileDeploymentBackend(store)
        real_read_meta = backend._read_meta
        raced = False

        async def read_then_peer_promotes(org_id, project_id):
            nonlocal raced
            meta = await real_read_meta(org_id, project_id)
            if not raced and project_id == 'rocketride.raced':
                raced = True
                await peer_backend.set_artifact_state(org_id, project_id, app['version'], 'ready', ACTOR)
                await peer_backend.set_build(
                    org_id, project_id, app['version'], {'status': 'ok', 'endedAt': 2.0, 'attempt': 1}
                )
            return meta

        monkeypatch.setattr(backend, '_read_meta', read_then_peer_promotes)
        assert await backend.fail_incomplete_deploys('local', ACTOR) == 0

        final_entry = (await peer_backend.versions('local', 'rocketride.raced'))[0]
        assert final_entry['state'] == 'ready'
        assert final_entry['metadata']['build']['status'] == 'ok'
        assert await store.read_file(content_file) == 'built'

    @pytest.mark.asyncio
    async def test_scan_org_builds_skips_corrupt_meta_and_keeps_healthy(self, store, backend):
        app = {'kind': 'app', 'id': 'rocketride.ok', 'name': 'ok'}
        await backend.publish('local', 'rocketride.ok', app, ACTOR)
        await backend.set_build('local', 'rocketride.ok', 1, {'status': 'queued'})
        await backend.publish('local', 'rocketride.bad', app, ACTOR)
        store._get_full_path('orgs/local/files/.deployments/rocketride.bad/meta.json').write_bytes(b'{corrupt')
        rows = await backend._scan_org_builds('local', ('queued',))
        assert [r['projectId'] for r in rows] == ['rocketride.ok']

    @pytest.mark.asyncio
    async def test_is_withdrawn_version_distinguishes_withdrawn_private(self, backend):
        from ai.account.app_deploy import is_withdrawn_version

        await backend.publish('local', 'rocketride.wd', {**PIPE, 'project_id': 'wd'}, ACTOR)
        await backend.set_artifact_state('local', 'rocketride.wd', 1, 'submit', ACTOR)
        await backend.set_artifact_state('local', 'rocketride.wd', 1, 'private', ACTOR)
        await backend.publish('local', 'rocketride.inc', {**PIPE, 'project_id': 'inc'}, ACTOR)

        class _Acct:
            async def deployments_history(self, org_id, project_id, team_id=None, list_args=None):
                return await backend.history(org_id, project_id, team_id, list_args)

        assert await is_withdrawn_version(_Acct(), 'local', 'rocketride.wd', 1) is True
        assert await is_withdrawn_version(_Acct(), 'local', 'rocketride.inc', 1) is False

    @pytest.mark.asyncio
    async def test_iter_enabled_skips_corrupt_meta_and_keeps_healthy(self, store, backend, monkeypatch):
        await backend.publish('local', 'rocketride.bad', {**PIPE, 'project_id': 'bad'}, ACTOR)
        await backend.publish_set('local', 'pipe', 'rocketride.bad', AUD_PUBLIC, 1, {}, ACTOR)
        await backend.publish('local', 'rocketride.ok', {**PIPE, 'project_id': 'ok'}, ACTOR)
        await backend.publish_set('local', 'pipe', 'rocketride.ok', AUD_PUBLIC, 1, {}, ACTOR)
        store._get_full_path('orgs/local/files/.deployments/rocketride.bad/meta.json').write_bytes(b'{corrupt')

        seen = [dep['projectId'] async for dep in backend.iter_enabled()]
        assert seen == ['rocketride.ok']

        async def _io_error(_path):
            raise StorageError('store unavailable')

        monkeypatch.setattr(store, 'read_file', _io_error)
        with pytest.raises(StorageError, match='store unavailable'):
            _ = [dep async for dep in backend.iter_enabled()]
