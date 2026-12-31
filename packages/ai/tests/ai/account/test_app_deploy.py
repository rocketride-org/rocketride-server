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

"""Contract tests for app publish control (``rrext_deploy_app``) + the rail's app branch.

DEPLOY = copy code to the server (the generic ``rrext_deploy add`` verb;
``handle_app_add`` is its app branch — zip transport, unpacked at receipt).
The REVIEW state lives on the DEPLOYMENT (private -> submit -> ready |
rejected); ``submit`` flips it, admin approve/reject move it on. PUBLISH
binds a deployment to an audience (user | team | public; no org rung) as a
pure pointer (born 'enabled') — a public binding needs a 'ready' deployment,
internal bindings accept any non-'failed' one. App ids are partitioned by the
caller's developer namespace, and a version's bundle is only reachable when a
caller-visible binding serves it (public counts only when the deployment is
'ready') or the caller deployed it — the security contract under test.

The registry backend (``account.deployments_*`` + ``publish_*``) is faked
with an in-memory registry; the handler's own logic (argument validation,
target resolution, the scope walk, the entitlement checks) runs for real.
"""

import io
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai.account import account as account_singleton
from ai.account import manifest_push
from ai.account.app_deploy import (
    _APP_DONE_SESSION_CHANGED,
    _APP_READ_SESSION_CHANGED,
    _APP_SESSION_CHANGED,
    _REPLY_MAX_CHARS,
    _rail_entry,
    artifact_file_url,
    developer_id_required,
    entitled_version_dirs,
    handle_app_add,
    handle_deploy_app,
    manifest_snapshot,
    namespace_of,
    open_version_dirs,
    publish_block_of,
    resolve_app_pins,
)
from ai.account.store import Store

from ..linear_time import assert_linear_time


# =============================================================================
# FAKES — conn + in-memory deployments registry
# =============================================================================


class _FakeConn:
    """Minimal TaskConn stand-in: account info + response builders."""

    def __init__(self, user_id='u1', org_id='org1', teams=None, authenticated=True, developer_id='acme'):
        # Account info mirrors the dict-shaped organization the handler accepts
        self._account_info = (
            SimpleNamespace(
                userId=user_id,
                displayName='User One',
                email='u1@example.com',
                organization={'id': org_id, 'teams': teams or [], 'developerId': developer_id},
            )
            if authenticated
            else None
        )
        # Content writes go through Store.file_store(internal) — the process
        # singleton (see the content_store fixture) — NOT through conn state,
        # so no store fake exists here to drift from the real surface.
        self._server = SimpleNamespace()

    def build_response(self, request, body=None):
        """Success envelope — shape is this fake's own convention."""
        return {'success': True, 'body': body or {}}

    def build_error(self, request, message):
        """Error envelope — shape is this fake's own convention."""
        return {'success': False, 'message': message}


class _FakeRegistry:
    """In-memory rail + publish rows patched over the account singleton."""

    def __init__(self):
        # Registry entries: [{version, sha256, state, metadata, publishedBy, ...}]
        self.versions = []
        # Registry version -> artifact dict
        self.artifacts = {}
        # (app_id, audience_key) -> publish row (contract shape)
        self.publishes = {}
        # Call records for assertions
        self.publish_calls = []
        self.set_calls = []
        # Appended history rows (the review-thread writer's capture)
        self.history = []

    def add_version(
        self, version, app_version, publisher_id='dev1', kind='app', state='ready', manifest=None, build='ok'
    ):
        """Seed one deployed registry version + its artifact.

        ``build`` is the version's metadata.build.status — 'ok' by default
        (a servable version is the normal case; the worker stamps it after
        compiling); pass 'queued'/'building'/'failed' to exercise the built
        gates, or None to omit the build blob entirely (an unbuilt row).
        """
        metadata = {'manifest': manifest or {'name': 'Brandy', 'version': app_version}}
        if build is not None:
            metadata['build'] = {'status': build}
        self.versions.append(
            {
                'version': version,
                # Both real rails stamp the version's kind on its entry (app|pipe|node)
                'kind': kind,
                'sha256': f'sha-{version}',
                'state': state,
                'metadata': metadata,
                'publishedAt': 1000 + version,
                'publishedBy': {'userId': publisher_id, 'display': 'Dev', 'email': 'dev@example.com'},
                'comment': f'v{app_version}',
                # Same shape the real backend records — the content home (and
                # therefore the servable dist/ dir) derives from this path.
                'artifactPath': f'orgs/org1/files/.deployments/acme.brandy/v{version:06d}-fakesha{version}.json',
            }
        )
        self.artifacts[version] = {
            'kind': kind,
            'appId': 'acme.brandy',
            'moduleId': 'acme_brandy',
            'name': 'Brandy',
            'appVersion': app_version,
        }

    @staticmethod
    def _key(audience):
        """The fake's audience key (mirrors the backends' encodings)."""
        return f'{audience["type"]}~{audience.get("id", "")}'

    def seed_publish(self, audience, version, art_state=None):
        """Bind one audience to a version (binding born 'enabled').

        The REVIEW state lives on the deployment, so ``art_state`` (when
        given) sets that version's deployment state; the read fakes join it
        back onto the row as ``artifactState``.
        """
        if art_state is not None:
            for v in self.versions:
                if int(v.get('version', 0)) == int(version):
                    v['state'] = art_state
        self.publishes[('acme.brandy', self._key(audience))] = {
            'orgId': 'org1',
            'appId': 'acme.brandy',
            'audience': dict(audience),
            'version': version,
            'state': 'enabled',
            'snapshot': {'name': 'Brandy'},
            'publishedAt': 2000 + version,
        }

    def install(self, monkeypatch):
        """Patch the account singleton's rail + publish methods."""

        async def deployments_versions(org_id, project_id):
            # The rail is ORG-scoped (every fake row belongs to org1) — the
            # serving resolvers' developer-org arm depends on this scoping.
            return list(self.versions) if org_id in ('org1', 'local') else []

        async def deployments_artifact(org_id, project_id, version):
            return self.artifacts[version]

        async def deployments_version_entries(wanted):
            # The registry entries of many versions in one read, as both real backends answer it
            return {
                (org_id, project_id, version): dict(entry)
                for org_id, project_id, version in wanted
                for entry in self.versions
                if org_id in ('org1', 'local') and int(entry.get('version', 0)) == version
            }

        async def deployments_publish(org_id, project_id, artifact, actor, comment='', metadata=None, state=None):
            self.publish_calls.append({'artifact': artifact, 'actor': actor, 'comment': comment, 'metadata': metadata})
            version = len(self.versions) + 1
            entry = {
                'version': version,
                'kind': str(artifact.get('kind') or 'pipe'),
                'sha256': 'sha-new',
                'state': state or ('private' if artifact.get('kind') == 'app' else 'ready'),
                'metadata': metadata or {},
                'publishedAt': 3000,
                'publishedBy': actor,
                'comment': comment,
                # Same shape the real backend records — handle_app_add derives
                # the content home from this path's .json sibling.
                'artifactPath': f'orgs/{org_id}/files/.deployments/{project_id}/v{version:06d}-shanew00.json',
            }
            self.versions.append(entry)
            self.artifacts[entry['version']] = artifact
            return entry

        def _art_state(version):
            """The deployment's review state (from the rail), for publish rows."""
            for v in self.versions:
                if int(v.get('version', 0)) == int(version):
                    return str(v.get('state') or '')
            return ''

        def _row_kind(row):
            """A publish row's kind: the kind of the version it points at, as both real backends read it."""
            for v in self.versions:
                if int(v.get('version', 0)) == int(row.get('version') or 0):
                    return str(v.get('kind') or 'pipe')
            return 'pipe'

        def _art_build(version):
            """The deployment's build status (from the rail), for publish rows."""
            for v in self.versions:
                if int(v.get('version', 0)) == int(version):
                    metadata = v.get('metadata') or {}
                    return str((metadata.get('build') or {}).get('status') or '')
            return ''

        async def set_artifact_state(org_id, project_id, version, new_state, actor):
            # The REAL transition guard runs in the fake too — a handler
            # requesting an edge the backend forbids must fail HERE, not
            # only in production (the mock-drift lesson).
            from ai.account.deployment_backend import _assert_review_transition

            for v in self.versions:
                if int(v.get('version', 0)) == int(version):
                    _assert_review_transition(str(v.get('state') or ''), new_state)
                    v['state'] = new_state
                    return dict(v)
            raise KeyError(version)

        async def deployments_set_build(org_id, project_id, version, build):
            for v in self.versions:
                if int(v.get('version', 0)) == int(version):
                    meta = dict(v.get('metadata') or {})
                    meta['build'] = dict(build)
                    v['metadata'] = meta
                    return dict(v)
            raise KeyError(version)

        async def publish_set(org_id, kind, app_id, audience, version, snapshot, actor):
            row = {
                'orgId': org_id,
                'appId': app_id,
                # The real backends key by {type,id} and DECODE the audience
                # from the key on the way out — the resolver's display keys
                # (name/handle) land in history data, never on publish rows.
                'audience': {'type': audience['type'], 'id': audience.get('id', '')},
                'version': version,
                'state': 'enabled',
                'artifactState': _art_state(version),
                'snapshot': dict(snapshot or {}),
                'publishedAt': 4000,
            }
            self.publishes[(app_id, self._key(audience))] = row
            self.set_calls.append({'audience': dict(audience), 'version': version, 'snapshot': snapshot})
            return row

        def _art_path(version):
            """The deployment's registry JSON path, for publish rows."""
            for v in self.versions:
                if int(v.get('version', 0)) == int(version):
                    return str(v.get('artifactPath') or '')
            return ''

        def _with_state(row):
            """Refresh the joined artifactState/artifactBuild/artifactPath
            (the deployment may have moved) — the same join both real
            backends perform.
            """
            return {
                **row,
                'artifactState': _art_state(row.get('version')),
                'artifactBuild': _art_build(row.get('version')),
                'artifactPath': _art_path(row.get('version')),
            }

        async def publish_get(org_id, kind, app_id, audience):
            row = self.publishes.get((app_id, self._key(audience)))
            return None if not row or row.get('state') == 'removed' else _with_state(row)

        async def publish_of_app(org_id, kind, app_id):
            # The real readers filter by kind; so does the fake
            return [
                _with_state(r)
                for (aid, _), r in self.publishes.items()
                if aid == app_id and r.get('state') != 'removed' and _row_kind(r) == kind
            ]

        async def publish_list(org_id, kind, audiences):
            keys = {self._key(a) for a in audiences}
            return [
                _with_state(r)
                for (aid, key), r in self.publishes.items()
                if key in keys and r.get('state') != 'removed' and _row_kind(r) == kind
            ]

        async def publish_set_state(org_id, kind, app_id, audience, state, actor):
            row = self.publishes[(app_id, self._key(audience))]
            row['state'] = state
            return _with_state(row)

        async def deployments_history_append(org_id, project_id, action, actor, version=None, data=None):
            self.history.append(
                {
                    'orgId': org_id,
                    'projectId': project_id,
                    'action': action,
                    'actor': actor,
                    'version': version,
                    'data': data,
                }
            )

        # The suite's default is the REVIEW-LADDER server (the full
        # private -> submit -> ready track under test). The singleton is
        # whichever edition this environment built — OSS pins the ladder
        # OFF — so pin it ON here; the no-ladder arm has its own tests.
        monkeypatch.setattr(account_singleton, 'review_ladder', True, raising=False)

        for name, fn in (
            ('deployments_versions', deployments_versions),
            ('deployments_artifact', deployments_artifact),
            ('deployments_version_entries', deployments_version_entries),
            ('deployments_publish', deployments_publish),
            ('set_artifact_state', set_artifact_state),
            ('deployments_set_build', deployments_set_build),
            ('publish_set', publish_set),
            ('publish_get', publish_get),
            ('publish_of_app', publish_of_app),
            ('publish_list', publish_list),
            ('publish_set_state', publish_set_state),
            ('deployments_history_append', deployments_history_append),
        ):
            monkeypatch.setattr(account_singleton, name, fn, raising=False)


def _request(subcommand, **args):
    """Build a raw rrext_deploy_app DAP request dict."""
    return {'command': 'rrext_deploy_app', 'arguments': {'subcommand': subcommand, 'appId': 'acme.brandy', **args}}


@pytest.fixture
def registry(monkeypatch):
    """Fresh in-memory registry installed over the account singleton."""
    reg = _FakeRegistry()
    reg.install(monkeypatch)
    return reg


@pytest.fixture
def content_store(monkeypatch, tmp_path):
    """The REAL Store singleton over a temp filesystem backend.

    The receipt's content writes go through Store.file_store with the
    internal identity — the actual resolve_scope path runs, and the bytes
    land under this directory. No store fake: a call against a method the
    real Store lacks fails here exactly as it would in production.
    """
    monkeypatch.setenv('RR_STORE_URL', f'filesystem://{tmp_path}')
    Store.reset()
    yield tmp_path
    Store.reset()


def _written(root):
    """Physical files under the temp store root: relative posix path -> bytes.

    The filesystem store's own lock folder (``.rr-locks``, its lock files kept on purpose) holds no content.
    """
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob('*')
        if p.is_file() and p.relative_to(root).parts[0] != '.rr-locks'
    }


@pytest.fixture
def quiet_push(monkeypatch):
    """Silence the publish handler's manifest refresh push; record calls."""
    calls = []

    async def push_refresh(server, user_id, source):
        calls.append({'user_id': user_id, 'source': source})

    monkeypatch.setattr(manifest_push, 'push_refresh', push_refresh)
    return calls


# Standard team roster used across tests: caller is in team t1 ('Development')
# The caller's team, on which they may publish apps (a team rung needs app.publish on that team)
_TEAMS = [{'id': 't1', 'name': 'Development', 'permissions': ['app.publish']}]

AUD_USER = {'type': 'user', 'id': 'u1'}
AUD_TEAM = {'type': 'team', 'id': 't1'}
AUD_PUBLIC = {'type': 'public', 'id': ''}


# =============================================================================
# AUTH + ARGUMENT VALIDATION
# =============================================================================


@pytest.mark.asyncio
async def test_requires_authenticated_connection(registry):
    """An unauthenticated connection is refused outright."""
    conn = _FakeConn(authenticated=False)
    result = await handle_deploy_app(conn, _request('versions'))
    assert result['success'] is False
    assert 'authenticated' in result['message']


@pytest.mark.asyncio
async def test_requires_app_id(registry):
    """Every subcommand requires an appId."""
    conn = _FakeConn()
    request = {'command': 'rrext_deploy_app', 'arguments': {'subcommand': 'versions'}}
    result = await handle_deploy_app(conn, request)
    assert result['success'] is False
    assert 'appId' in result['message']


@pytest.mark.asyncio
async def test_unknown_subcommand_errors(registry):
    """An unknown subcommand reports itself instead of falling through."""
    conn = _FakeConn()
    result = await handle_deploy_app(conn, _request('promote'))
    assert result['success'] is False
    assert 'promote' in result['message']


# =============================================================================
# A BARE SLUG — the caller's own app, under the name its upload stored
# =============================================================================


@pytest.fixture
def named_rail(registry, monkeypatch):
    """The rail answers under acme.brandy only, as both real stores key it, and records each name it is asked for.

    The shared fake's rail answers any name with the same rows, so it cannot tell a slug from the name the upload
    stored.
    """
    asked = []
    versions, entries = account_singleton.deployments_versions, account_singleton.deployments_version_entries

    async def deployments_versions(org_id, project_id):
        asked.append(project_id)
        return await versions(org_id, project_id) if project_id == 'acme.brandy' else []

    async def deployments_version_entries(wanted):
        asked.extend(project_id for _, project_id, _ in wanted)
        return await entries([w for w in wanted if w[1] == 'acme.brandy'])

    monkeypatch.setattr(account_singleton, 'deployments_versions', deployments_versions, raising=False)
    monkeypatch.setattr(account_singleton, 'deployments_version_entries', deployments_version_entries, raising=False)
    return SimpleNamespace(registry=registry, asked=asked)


@pytest.mark.asyncio
async def test_versions_where_and_build_log_read_a_bare_slug_as_the_callers_app(named_rail, content_store):
    """`app deploy brandy` stores acme.brandy: versions, where and build_log of `brandy` answer as acme.brandy's do."""
    named_rail.registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    named_rail.registry.seed_publish(AUD_USER, 1)
    dev = _FakeConn(teams=_TEAMS)

    answers = {}
    for sub, args in (('versions', {}), ('where', {}), ('build_log', {'version': 1})):
        full = await handle_deploy_app(dev, _request(sub, **args))
        bare = await handle_deploy_app(dev, _request(sub, appId='brandy', **args))
        assert full['success'] is True and bare == full, sub
        answers[sub] = bare['body']

    assert [v['registryVersion'] for v in answers['versions']['versions']] == [1]
    assert [(p['rung'], p['version']) for p in answers['where']['pins']] == [('personal', 1)]
    assert answers['build_log']['appId'] == 'acme.brandy'
    assert set(named_rail.asked) == {'acme.brandy'}


@pytest.mark.asyncio
async def test_publish_disable_and_remove_take_a_bare_slug(named_rail, quiet_push, monkeypatch):
    """`app deploy brandy --publish @me` publishes by the slug it sent: the pin lands on acme.brandy, disable and
    remove find it, and each change is announced under the registry name an open App Builder listens for.
    """
    from ai.modules.task import deploy_events

    announced = []

    async def broadcast_app_changed(server, org_id, app_id, action):
        announced.append((app_id, action))

    monkeypatch.setattr(deploy_events, 'broadcast_app_changed', broadcast_app_changed)
    named_rail.registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    dev = _FakeConn(teams=_TEAMS)

    published = await handle_deploy_app(dev, _request('publish', appId='brandy', version=1, target='@me'))
    assert published['success'] is True, published
    assert published['body']['publish']['appId'] == 'acme.brandy'
    for sub in ('disable', 'remove'):
        changed = await handle_deploy_app(dev, _request(sub, appId='brandy', target='@me'))
        assert changed['success'] is True, (sub, changed)

    assert named_rail.registry.publishes[('acme.brandy', named_rail.registry._key(AUD_USER))]['state'] == 'removed'
    assert announced == [('acme.brandy', 'publish'), ('acme.brandy', 'disable'), ('acme.brandy', 'remove')]


@pytest.mark.asyncio
async def test_submit_withdraw_and_reply_take_a_bare_slug(named_rail, quiet_push):
    """The review verbs find the version by the slug too, and the reply thread is the registry name's."""
    named_rail.registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    dev = _FakeConn(teams=_TEAMS)

    submitted = await handle_deploy_app(dev, _request('submit', appId='brandy', version=1))
    assert submitted['success'] is True, submitted
    assert named_rail.registry.versions[0]['state'] == 'submit'
    withdrawn = await handle_deploy_app(dev, _request('withdraw', appId='brandy', version=1))
    assert withdrawn['success'] is True, withdrawn
    assert named_rail.registry.versions[0]['state'] == 'private'
    replied = await handle_deploy_app(dev, _request('reply', appId='brandy', message='Icon fixed', version=1))
    assert replied['body'] == {'replied': True, 'appId': 'acme.brandy'}
    assert named_rail.registry.history[-1]['projectId'] == 'acme.brandy'
    assert set(named_rail.asked) == {'acme.brandy'}


@pytest.mark.asyncio
async def test_a_dotted_app_id_is_used_as_sent(named_rail):
    """A full id, the caller's own or another organization's, is never composed again."""
    dev = _FakeConn(teams=_TEAMS)
    for app_id in ('acme.brandy', 'other.brandy'):
        result = await handle_deploy_app(dev, _request('versions', appId=app_id))
        assert result['success'] is True
    assert set(named_rail.asked) == {'acme.brandy', 'other.brandy'}


@pytest.mark.asyncio
async def test_a_bare_slug_is_read_in_the_callers_own_namespace_only(named_rail, quiet_push):
    """Another organization's caller sending the same slug reads its own name, never acme.brandy."""
    named_rail.registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    beta = _FakeConn(user_id='u2', org_id='org2', teams=_TEAMS, developer_id='beta')

    listed = await handle_deploy_app(beta, _request('versions', appId='brandy'))
    assert listed == {'success': True, 'body': {'versions': []}}
    refused = await handle_deploy_app(beta, _request('publish', appId='brandy', version=1, target='@me'))
    assert refused['success'] is False
    assert named_rail.registry.set_calls == []
    assert set(named_rail.asked) == {'beta.brandy'}


@pytest.mark.asyncio
async def test_without_a_developer_id_a_bare_slug_gets_todays_answers(named_rail, quiet_push):
    """An organization with no developer id has no namespace to compose: the slug is read as sent, as before."""
    named_rail.registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    conn = _FakeConn(teams=_TEAMS, developer_id=None)

    listed = await handle_deploy_app(conn, _request('versions', appId='brandy'))
    assert listed == {'success': True, 'body': {'versions': []}}
    refused = await handle_deploy_app(conn, _request('publish', appId='brandy', version=1, target='@me'))
    assert refused['success'] is False
    assert refused['message'].startswith(developer_id_required('Deploying or publishing an app'))
    assert set(named_rail.asked) == {'brandy'}


# =============================================================================
# ADD — the generic rail door's app branch (zip transport)
# =============================================================================


def _app_zip(manifest=None, files=None):
    """An in-memory app SOURCE zip: src/ + package.json (+extras).

    Mirrors a REAL app's package.json shape: the semver at the TOP level
    (the control plane), the appManifest block without a version field.
    """
    manifest = manifest if manifest is not None else {'id': 'acme.brandy', 'name': 'Brandy'}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('src/App.tsx', 'export default () => null')
        archive.writestr('package.json', json.dumps({'name': 'brandy', 'version': '1.0.0', 'appManifest': manifest}))
        for name, content in (files or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _add_request(**args):
    """A raw rrext_deploy add request dict (kind='app' branch)."""
    return {'command': 'rrext_deploy', 'arguments': {'subcommand': 'add', 'kind': 'app', **args}}


@pytest.mark.asyncio
async def test_add_requires_data_and_valid_zip(registry):
    """The app branch refuses missing data, junk bytes, and manifest-less zips."""
    conn = _FakeConn()
    assert (await handle_app_add(conn, _add_request()))['success'] is False
    assert (await handle_app_add(conn, _add_request(data=b'not-a-zip')))['success'] is False

    # A zip without package.json/appManifest names the real problem
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('src/App.tsx', 'x')
    result = await handle_app_add(conn, _add_request(data=buffer.getvalue()))
    assert result['success'] is False
    assert 'package.json' in result['message']


@pytest.mark.asyncio
async def test_add_unpacks_zip_and_returns_rail_entry(registry, content_store):
    """The zip is retained at bundle/, unpacked at source/, and registered kind:'app'."""
    conn = _FakeConn()
    data = _app_zip(files={'assets/logo.svg': 'svg'})
    result = await handle_app_add(conn, _add_request(data=data, comment='first cut', metadata={'projectId': 'wc-1'}))

    # Registry records the app artifact with the FULL manifest as metadata
    assert len(registry.publish_calls) == 1
    call = registry.publish_calls[0]
    assert call['artifact']['kind'] == 'app'
    assert call['artifact']['appVersion'] == '1.0.0'
    assert call['metadata']['manifest']['id'] == 'brandy'  # the slug; the prefix is never stored
    assert 'publisher' not in call['metadata']['manifest']
    assert call['metadata']['projectId'] == 'wc-1'  # client working-copy provenance

    # The build lifecycle is born WITH the row: queued, attempt 0 — the rail
    # row IS the build job record (dist/ is written by the worker later).
    assert call['metadata']['build']['status'] == 'queued'

    # Content: retained transport zip + the unpacked SOURCE tree (dist/ is
    # the build worker's to write) — the artifact's .deployments sibling
    # directory, ONE convention with the platform seeder
    writes = _written(content_store)
    home = 'orgs/org1/files/.deployments/acme.brandy/v000001-shanew00'
    assert f'{home}/bundle/acme.brandy-v000001.zip' in writes
    assert writes[f'{home}/source/src/App.tsx'] == b'export default () => null'
    assert f'{home}/source/assets/logo.svg' in writes

    # One generic response shape for every kind: add -> {artifact}
    entry = result['body']['artifact']
    assert entry['registryVersion'] == 1
    assert entry['appVersion'] == '1.0.0'
    assert entry['message'] == 'first cut'
    # The deploy response reports the queued build immediately
    assert entry['buildStatus'] == 'queued'
    # Deploying published nothing anywhere
    assert registry.set_calls == []


#: Two pipes of an app source zip, one in the file's wrapper form, one flat
_SUMMARIZE_PIPE = json.dumps(
    {'pipeline': {'schema': 2, 'project_id': 'summarize', 'source': 'chat_1', 'components': []}}
)
_SHARED_PIPE = json.dumps({'schema': 2, 'project_id': 'shared', 'source': 'webhook_1', 'components': []})


def test_pipes_of_zip_lists_every_runnable_pipe_at_its_zip_path():
    """Every *.pipe entry with a project id, wrapped or flat, include extras outside the app root too; nothing else."""
    import hashlib

    from ai.account.app_deploy import pipes_of_zip

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('app/pipelines/summarize.pipe', _SUMMARIZE_PIPE)
        archive.writestr('shared/flat.pipe', _SHARED_PIPE)
        archive.writestr('app/pipelines/broken.pipe', '{not json')
        archive.writestr('app/pipelines/nameless.pipe', json.dumps({'pipeline': {'schema': 2, 'components': []}}))
        archive.writestr('app/src/App.tsx', 'x')
    pipes = pipes_of_zip(zipfile.ZipFile(io.BytesIO(buffer.getvalue())))

    assert pipes == [
        {
            'path': 'app/pipelines/summarize.pipe',
            'projectId': 'summarize',
            'sha256': hashlib.sha256(_SUMMARIZE_PIPE.encode()).hexdigest(),
        },
        {
            'path': 'shared/flat.pipe',
            'projectId': 'shared',
            'sha256': hashlib.sha256(_SHARED_PIPE.encode()).hexdigest(),
        },
    ]


def test_pipe_record_is_the_record_pipes_of_zip_gives_each_file():
    """ONE rule for a deploy's zip and the platform seeder's source folder: the same record per file."""
    from ai.account.app_deploy import pipe_record, pipes_of_zip

    files = {
        'app/pipelines/summarize.pipe': _SUMMARIZE_PIPE.encode(),
        'shared/flat.pipe': _SHARED_PIPE.encode(),
        'app/pipelines/broken.pipe': b'{not json',
        'app/pipelines/nameless.pipe': json.dumps({'pipeline': {'schema': 2, 'components': []}}).encode(),
        'app/pipelines/listed.pipe': json.dumps([{'project_id': 'not-an-object'}]).encode(),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for path, raw in files.items():
            archive.writestr(path, raw)

    records = [pipe_record(path, raw) for path, raw in files.items()]

    assert records[2:] == [None, None, None]
    assert pipes_of_zip(zipfile.ZipFile(io.BytesIO(buffer.getvalue()))) == [r for r in records if r is not None]


@pytest.mark.asyncio
async def test_add_records_the_versions_pipes_and_a_client_sent_list_never_stands(registry, content_store):
    """metadata.pipes is the server's, listed from the zip, written after the caller's metadata."""
    from ai.account.app_deploy import recorded_pipes

    conn = _FakeConn()
    forged = [{'path': 'pipelines/evil.pipe', 'projectId': 'evil', 'sha256': '0' * 64}]
    data = _app_zip(files={'pipelines/summarize.pipe': _SUMMARIZE_PIPE})
    result = await handle_app_add(conn, _add_request(data=data, metadata={'projectId': 'wc-1', 'pipes': forged}))

    assert result['success'] is True
    metadata = registry.publish_calls[0]['metadata']
    assert [pipe['path'] for pipe in metadata['pipes']] == ['pipelines/summarize.pipe']
    assert metadata['projectId'] == 'wc-1'
    # The pipe is unpacked at the path the record names, under source/
    home = 'orgs/org1/files/.deployments/acme.brandy/v000001-shanew00'
    assert _written(content_store)[f'{home}/source/pipelines/summarize.pipe'] == _SUMMARIZE_PIPE.encode()
    # A version with no pipes records an empty list; one deployed before the list reads as None
    assert recorded_pipes({'metadata': {'pipes': []}}) == []
    assert recorded_pipes({'metadata': {'manifest': {}}}) is None


@pytest.mark.asyncio
async def test_add_refuses_a_version_whose_pipe_carries_no_format_marker(registry, content_store):
    """Its first run would refuse it: the deploy refuses the version in the run's words, naming the file."""
    from ai.modules.task.pipeline import FORMAT_MARKER_MISSING

    unmarked = json.dumps({'pipeline': {'project_id': 'summarize', 'source': 'chat_1', 'components': []}})
    data = _app_zip(files={'pipelines/summarize.pipe': _SUMMARIZE_PIPE, 'pipelines/old.pipe': unmarked})
    result = await handle_app_add(_FakeConn(), _add_request(data=data))

    assert result['success'] is False
    assert result['message'] == f'pipelines/old.pipe: {FORMAT_MARKER_MISSING}'
    assert registry.publish_calls == [] and _written(content_store) == {}


@pytest.mark.asyncio
async def test_add_refuses_a_pipe_whose_other_source_has_a_bare_type(registry, content_store):
    """A run of the pipe may start from either source, and a start from chat_1 refuses its bare type: so does deploy."""
    hook = {'id': 'hook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    chat = {'id': 'chat_1', 'provider': 'rocketride.chat', 'config': {'mode': 'Source', 'type': 'chat'}}
    two = json.dumps({'pipeline': {'schema': 2, 'project_id': 'two', 'source': 'hook_1', 'components': [hook, chat]}})
    data = _app_zip(files={'pipelines/summarize.pipe': _SUMMARIZE_PIPE, 'pipelines/two.pipe': two})
    result = await handle_app_add(_FakeConn(), _add_request(data=data))

    assert result['success'] is False
    assert result['message'] == (
        'pipelines/two.pipe: Pipeline component "chat_1" is a source whose "type" is "chat": write the node\'s full '
        'name there too, "rocketride.chat"'
    )
    assert registry.publish_calls == [] and _written(content_store) == {}


def test_the_marker_check_reads_each_entry_once_however_often_a_name_repeats(monkeypatch):
    """A zip holding one pipe name many times is read entry by entry, never the last entry once per record."""
    import zipfile

    from ai.account.app_deploy import pipes_of_zip, unmarked_pipe

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for _ in range(50):
            archive.writestr('pipelines/summarize.pipe', _SUMMARIZE_PIPE)
    archive = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    pipes = pipes_of_zip(archive)
    assert len(pipes) == 50

    reads = []
    real_read = zipfile.ZipFile.read

    def counted(self, name, pwd=None):
        reads.append(name)
        return real_read(self, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, 'read', counted)
    assert unmarked_pipe(archive, pipes) is None
    # Fifty entries, fifty reads, each through its own ZipInfo: not fifty times fifty, and never by name
    assert len(reads) == 50
    assert all(isinstance(name, zipfile.ZipInfo) for name in reads)


@pytest.mark.parametrize(
    'raw',
    [
        pytest.param(json.dumps([{'schema': 2, 'project_id': 'listed', 'components': []}]), id='a list at the root'),
        pytest.param('// a comment\n{"schema": 2, "project_id": "commented", "components": []}', id='not strict JSON'),
    ],
)
@pytest.mark.asyncio
async def test_add_never_lists_a_pipe_that_is_no_json_object_so_its_marker_is_never_read(registry, content_store, raw):
    """No pipeline object, no runnable pipe: the deploy leaves the file out of the version's pipes and raises nothing."""
    data = _app_zip(files={'pipelines/summarize.pipe': _SUMMARIZE_PIPE, 'pipelines/odd.pipe': raw})
    result = await handle_app_add(_FakeConn(), _add_request(data=data))

    assert result['success'] is True
    assert [pipe['path'] for pipe in registry.publish_calls[0]['metadata']['pipes']] == ['pipelines/summarize.pipe']


@pytest.mark.asyncio
async def test_add_ticks_uploaded_on_the_card(registry, content_store):
    """A successful receipt broadcasts the org-scoped 'uploaded' card tick —
    the first server-side word of the build status ticker (the client's own
    'uploading' state hands over here; the worker ticks the rest).
    """
    conn = _FakeConn()
    events = []

    async def broadcast_server_event(event_type, message, org_id=None):
        events.append({'message': message, 'org_id': org_id})

    conn._server = SimpleNamespace(broadcast_server_event=broadcast_server_event)
    result = await handle_app_add(conn, _add_request(data=_app_zip()))
    assert result['success'] is True

    ticks = [e for e in events if e['message'].get('event') == 'apaevt_build_status']
    assert len(ticks) == 1
    assert ticks[0]['org_id'] == 'org1'
    body = ticks[0]['message']['body']
    assert (body['appId'], body['version'], body['status']) == ('acme.brandy', 1, 'uploaded')


@pytest.mark.asyncio
async def test_add_rejects_unsafe_zip_entries(registry, content_store):
    """Path traversal inside the archive is refused before any write."""
    conn = _FakeConn()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('remoteEntry.js', 'x')
        archive.writestr('package.json', json.dumps({'appManifest': {'id': 'acme.brandy', 'name': 'B'}}))
        archive.writestr('../escape.js', 'evil')
    result = await handle_app_add(conn, _add_request(data=buffer.getvalue()))
    assert result['success'] is False
    assert 'unsafe path' in result['message']
    assert _written(content_store) == {}


#: Paths the env-file rule refuses: every spelling of a developer .env file
_ENV_FILES = (
    '.env',
    '.env.local',
    '.env.production',
    '.ENV',
    '.env ',
    '.env.',
    'prod.env',
    '.flaskenv',
    '.envrc',
    '.env-production',
    '.env_local',
    '.env~',
    'apps/brandy-ui/.env.local',
    'apps\\brandy-ui\\.env',
    'cfg/.env/x',
    'cfg/.ENV/settings.json',
    'cfg/.env/.env.example',
    # The credentials files beside them: exact names, any case, trailing dots/spaces trimmed
    'apps/brandy-ui/.Dev.Vars ',
    '.netrc.',
)

#: Paths the rule allows: the secret-free templates and names that only resemble an env file
_NOT_ENV_FILES = (
    # A token-free .npmrc is legitimate registry config, not refused by name
    '.npmrc',
    '.env.example',
    '.env.sample',
    '.ENV.TEMPLATE',
    'apps/brandy-ui/.env.example',
    '.environment',
    '.envoy.yaml',
    'environment.ts',
    'src/env.ts',
    'envs/prod.json',
    '',
)


@pytest.mark.parametrize('path', _ENV_FILES)
def test_is_env_file_names_every_spelling_of_a_env_file(path):
    """Any case, trailing dots and spaces, either separator, and anything under a .env folder."""
    from ai.account.file_store import is_env_file

    assert is_env_file(path) is True


@pytest.mark.parametrize('path', _NOT_ENV_FILES)
def test_is_env_file_allows_the_templates_and_lookalikes(path):
    """``.env.example`` and friends are secret-free; ``.environment`` and ``environment.ts`` are not env files."""
    from ai.account.file_store import is_env_file

    assert is_env_file(path) is False


# The one table every env-file predicate is tested against (both SDK packers, the agent's predicate and this
# door), so the copies cannot drift: NTFS stream suffixes and 8.3 short names included
_ENV_FILE_CASES = json.loads(
    (Path(__file__).resolve().parents[5] / 'testdata' / 'contracts' / 'env_file_cases.json').read_text(encoding='utf-8')
)['cases']


def test_the_shared_env_file_table_is_read():
    """The table loads and is not trimmed to nothing."""
    assert len(_ENV_FILE_CASES) > 50


@pytest.mark.parametrize('case', _ENV_FILE_CASES, ids=lambda case: repr(case['path']))
def test_is_env_file_answers_the_shared_table(case):
    """is_env_file and is_credentials_file give the table's answer for every path."""
    from ai.account.file_store import is_credentials_file, is_env_file

    assert is_env_file(case['path']) is case['refused']
    assert is_credentials_file(case['path']) is case['credentials']


@pytest.mark.parametrize('entry', ['apps/brandy-ui/.Dev.Vars ', '.netrc.', '.netrc'])
def test_a_credentials_file_is_refused_as_what_it_is(entry):
    """``.dev.vars`` and ``.netrc`` are refused by name, but the refusal never calls them .env files."""
    from ai.account.app_deploy import env_file_refusal

    assert env_file_refusal(entry) == (
        f'{entry} is a credentials file: uploads never include it. Remove it or add it to .gitignore. '
        'Credentials live in Agent Connections.'
    )


def test_a_env_file_keeps_the_env_file_refusal():
    """The .env family keeps its own wording."""
    from ai.account.app_deploy import env_file_refusal

    assert env_file_refusal('apps/brandy-ui/.env.local') == _env_refusal('apps/brandy-ui/.env.local')


def _env_refusal(entry):
    """The refusal every door and packer words for an upload carrying a .env file.

    A credentials file (``.dev.vars``, ``.netrc``) gets its own wording.
    """
    if re.split(r'[\\/]', entry)[-1].rstrip('. ').lower() in ('.dev.vars', '.netrc'):
        return (
            f'{entry} is a credentials file: uploads never include it. Remove it or add it to .gitignore. '
            'Credentials live in Agent Connections.'
        )
    return (
        f'{entry} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. '
        'Credentials live in Agent Connections; public build-time settings do not come from .env files; '
        "put them in the app's own source (a config module)."
    )


def _raw_zip(entries):
    """An app source zip whose extra entry names are written VERBATIM.

    ``zipfile`` rewrites ``os.sep`` to ``/`` when it builds a ``ZipInfo``
    from a name (so on Windows ``writestr('a\\\\b')`` stores ``a/b``);
    setting ``filename`` after construction keeps a backslash or a
    trailing slash exactly as a hand-made zip would carry it. A name
    listed twice is written twice (a duplicate entry).

    Args:
        entries: ``[(name, content)]`` in zip order.

    Returns:
        The zip bytes.
    """
    import warnings

    buffer = io.BytesIO(_app_zip())
    with zipfile.ZipFile(buffer, 'a') as archive, warnings.catch_warnings():
        warnings.simplefilter('ignore')  # zipfile warns on a duplicate name
        for name, content in entries:
            info = zipfile.ZipInfo('placeholder')
            info.filename = name
            archive.writestr(info, content)
    return buffer.getvalue()


def _entry_as_read(data, name):
    """The entry name as the server's ``zipfile`` reads it back (Windows turns ``\\\\`` into ``/``)."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return next(n for n in archive.namelist() if n.replace('\\', '/') == name.replace('\\', '/'))


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', _ENV_FILES)
async def test_add_refuses_an_upload_carrying_a_env_file(registry, content_store, entry):
    """A zip carrying a .env file is refused whole, naming the entry, before any row or byte is stored.

    Backslash names are written verbatim (``_raw_zip``), so the door sees
    them as a hand-made zip carries them on every platform.
    """
    conn = _FakeConn()
    data = _raw_zip([(entry, 'OPENAI_API_KEY=sk-secret')])
    result = await handle_app_add(conn, _add_request(data=data))

    assert result['success'] is False
    assert result['message'] == _env_refusal(_entry_as_read(data, entry))
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'entries, named',
    [
        # A directory entry named .env (trailing slash): the folder alone is refused
        ([('cfg/.env/', '')], 'cfg/.env/'),
        # Backslash separators all the way down, under a .env folder
        ([('cfg\\.env\\settings.json', '{}')], 'cfg\\.env\\settings.json'),
        # The same .env entry twice: refused by name, not passed on the second copy
        ([('.env.local', 'A=1'), ('.env.local', 'A=2')], '.env.local'),
        # A benign duplicate does not hide a .env file behind it
        ([('src/util.ts', 'x'), ('src/util.ts', 'y'), ('prod.env', 'A=1')], 'prod.env'),
    ],
)
async def test_add_refuses_a_env_file_in_any_entry_shape(registry, content_store, entries, named):
    """Directory entries, backslash names and duplicate entries are all read by the one rule."""
    conn = _FakeConn()
    data = _raw_zip(entries)
    result = await handle_app_add(conn, _add_request(data=data))

    assert result['success'] is False
    assert result['message'] == _env_refusal(_entry_as_read(data, named))
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['.env::$DATA', '.env:x', 'src/a:b.ts', 'docs/README.md:Zone.Identifier'])
async def test_add_refuses_an_entry_name_holding_a_colon_before_anything_is_stored(registry, content_store, entry):
    """A ':' in an entry name is refused at the guard, not at the store write after a version is allocated."""
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_raw_zip([(entry, 'x')])))

    assert result['success'] is False
    assert result['message'] == f"{entry}: a file name may not contain ':'."
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.parametrize(
    'entry, message',
    [
        ('sample.env', _env_refusal('sample.env')),
        ('docs/.env.local', _env_refusal('docs/.env.local')),
        ('.env:x', ".env:x: a file name may not contain ':'."),
    ],
)
def test_a_pipe_bundle_is_refused_by_the_same_guard(entry, message):
    """The pipe-bundle door shares ``_zip_guard``: a hand-made bundle carrying a .env file or a ':' name is refused."""
    import re

    from ai.account.pipe_bundle import read_pipe_bundle

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(
            'docBrain.pipe', json.dumps({'schema': 2, 'project_id': 'docBrain', 'name': 'Doc Brain', 'components': []})
        )
        archive.writestr(entry, 'OPENAI_API_KEY=sk-secret')
    with pytest.raises(ValueError, match=f'^{re.escape(message)}$'):
        read_pipe_bundle(buffer.getvalue())


@pytest.mark.asyncio
async def test_add_accepts_the_env_templates(registry, content_store):
    """The secret-free templates and lookalike names deploy and unpack like any source file."""
    conn = _FakeConn()
    files = {'.env.example': 'OPENAI_API_KEY=', '.environment': 'x', 'src/environment.ts': 'x', '.envoy.yaml': 'x'}
    result = await handle_app_add(conn, _add_request(data=_app_zip(files=files)))

    assert result['success'] is True, result
    home = 'orgs/org1/files/.deployments/acme.brandy/v000001-shanew00'
    writes = _written(content_store)
    for name in files:
        assert f'{home}/source/{name}' in writes


# The one table of .npmrc contents every copy of the content check is tested against (both SDK packers and this
# door), so the copies cannot drift: quoted keys, Unicode whitespace, array keys, comments, environment references
_NPMRC_CASES = json.loads(
    (Path(__file__).resolve().parents[5] / 'testdata' / 'contracts' / 'npmrc_content_cases.json').read_text(
        encoding='utf-8'
    )
)['cases']

# The table's contents that hold a credential, and those that do not
_NPMRC_WITH_TOKEN = [case['content'] for case in _NPMRC_CASES if case['refused']]
_NPMRC_WITHOUT_TOKEN = [case['content'] for case in _NPMRC_CASES if not case['refused']]


def _npmrc_refusal(entry):
    """The refusal every door and packer words for an upload carrying a token-bearing .npmrc."""
    return (
        f'{entry} holds a registry credential (_authToken, _auth or _password): uploads never include one. '
        'Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.'
    )


def test_the_shared_npmrc_table_is_read():
    """The table loads, holds both answers, and is not trimmed to nothing."""
    assert len(_NPMRC_CASES) > 40
    assert _NPMRC_WITH_TOKEN and _NPMRC_WITHOUT_TOKEN


@pytest.mark.parametrize('case', _NPMRC_CASES, ids=lambda case: repr(case['content']))
def test_npmrc_holds_token_answers_the_shared_table(case):
    """npmrc_holds_token gives the table's answer for every content, read as npm's ini parser reads it."""
    from ai.account.file_store import npmrc_holds_token

    assert npmrc_holds_token(case['content'].encode('utf-8')) is case['refused']


@pytest.mark.parametrize(
    'make, holds',
    [(lambda size: b';' * size, False), (lambda size: b'x;' * (size // 2) + b'_authToken=npm_old', True)],
    ids=['markers only', 'a credential behind them'],
)
@pytest.mark.full
def test_npmrc_holds_token_reads_a_4_mb_line_of_comment_markers_in_linear_time(make, holds):
    """Text behind any number of comment markers is read in one pass (linear_time.py); a 4 MB line gets its answer."""
    from ai.account.file_store import npmrc_holds_token

    assert_linear_time(npmrc_holds_token, make(25_000), make(100_000))
    assert npmrc_holds_token(make(4_000_000)) is holds


@pytest.mark.parametrize(
    'path, expected',
    [
        ('.npmrc', True),
        ('apps/brandy-ui/.NPMRC. ', True),
        ('NPMRC~1', True),
        ('npmrc', False),
        ('.npmrc.bak', False),
        ('NPMRC~1.TXT', False),
    ],
)
def test_is_npmrc_file_reads_the_name_as_the_env_rule_does(path, expected):
    """Any case, trailing dots and spaces dropped, and the 8.3 short name; the content check reads only these."""
    from ai.account.file_store import is_npmrc_file

    assert is_npmrc_file(path) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize('content', _NPMRC_WITH_TOKEN, ids=repr)
async def test_add_refuses_an_npmrc_holding_a_registry_credential(registry, content_store, content):
    """A zip whose .npmrc holds a credential is refused whole, naming the entry, before anything is stored."""
    conn = _FakeConn()
    data = _app_zip(files={'apps/brandy-ui/.npmrc': content})
    result = await handle_app_add(conn, _add_request(data=data))

    assert result['success'] is False
    assert result['message'] == _npmrc_refusal('apps/brandy-ui/.npmrc')
    assert 'npm_secret' not in result['message']
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('content', _NPMRC_WITHOUT_TOKEN, ids=repr)
async def test_add_accepts_an_npmrc_without_a_credential(registry, content_store, content):
    """A token-free .npmrc deploys and unpacks like any source file."""
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_app_zip(files={'.npmrc': content})))

    assert result['success'] is True, result
    home = 'orgs/org1/files/.deployments/acme.brandy/v000001-shanew00'
    assert f'{home}/source/.npmrc' in _written(content_store)


def test_a_pipe_bundle_carrying_a_token_npmrc_is_refused_by_the_same_guard():
    """The pipe-bundle door shares ``_zip_guard``, so the .npmrc content check holds there too."""
    import re

    from ai.account.pipe_bundle import read_pipe_bundle

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(
            'docBrain.pipe', json.dumps({'schema': 2, 'project_id': 'docBrain', 'name': 'Doc Brain', 'components': []})
        )
        archive.writestr('.npmrc', '//registry.npmjs.org/:_authToken=npm_secret\n')
    with pytest.raises(ValueError, match=f'^{re.escape(_npmrc_refusal(".npmrc"))}$'):
        read_pipe_bundle(buffer.getvalue())


@pytest.mark.asyncio
async def test_add_ignores_a_manifest_prefix_and_binds_the_deploying_org(registry, content_store):
    """The manifest carries the SLUG; whatever precedes its last dot is ignored.

    An org declaring 'rocketride.pipeBuilder' in its own manifest does not
    deploy into the platform namespace: the prefix is dropped as if it had
    never been written and the app is registered as <its developer id>.<slug>.
    """
    conn = _FakeConn(developer_id='xyz')
    data = _app_zip(manifest={'id': 'rocketride.pipeBuilder', 'name': 'Fake', 'version': '1.0.0'})
    result = await handle_app_add(conn, _add_request(data=data))
    assert result['success'] is True
    call = registry.publish_calls[0]
    assert call['artifact']['appId'] == 'xyz.pipeBuilder'
    assert call['artifact']['moduleId'] == 'xyz_pipeBuilder'
    assert call['metadata']['manifest']['id'] == 'pipeBuilder'


@pytest.mark.asyncio
async def test_add_takes_the_slug_from_a_bare_manifest_id(registry, content_store):
    """A manifest written under the slug rule deploys under the org's namespace."""
    conn = _FakeConn(developer_id='xyz')
    data = _app_zip(manifest={'id': 'brandy', 'name': 'Brandy', 'version': '1.0.0'})
    result = await handle_app_add(conn, _add_request(data=data))
    assert result['success'] is True
    assert registry.publish_calls[0]['artifact']['appId'] == 'xyz.brandy'


@pytest.mark.asyncio
async def test_add_refuses_a_slug_that_breaks_the_grammar(registry, content_store):
    """The remainder after the last dot must be an address segment."""
    conn = _FakeConn(developer_id='xyz')
    data = _app_zip(manifest={'id': 'acme.bad slug', 'name': 'Bad', 'version': '1.0.0'})
    result = await handle_app_add(conn, _add_request(data=data))
    assert result['success'] is False
    assert 'appManifest.id' in result['message']
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('field', 'value', 'named'),
    [
        ('shells', 'saas', 'appManifest.shells'),
        ('categories', ['tools', 7], 'appManifest.categories.1'),
        ('requiredPermissions', 'sys.admin', 'appManifest.requiredPermissions'),
        ('mode', 'premium', 'appManifest.mode'),
        ('mode', 3, 'appManifest.mode'),
        ('authenticated', 'false', 'appManifest.authenticated'),
        ('name', {'en': 'Brandy'}, 'appManifest.name'),
        ('contributes', {'configuration': ['not', 'an', 'object']}, 'appManifest.contributes.configuration'),
    ],
)
async def test_add_refuses_a_manifest_value_no_app_entry_can_carry(registry, content_store, field, value, named):
    """A value the app entry type cannot carry is refused at deploy, naming the field; nothing is written."""
    conn = _FakeConn()
    data = _app_zip(manifest={'id': 'acme.brandy', 'name': 'Brandy', field: value})

    result = await handle_app_add(conn, _add_request(data=data))

    # Refused naming the field, before any version was allocated or any byte written
    assert result['success'] is False
    assert named in result['message'] and 'cannot be deployed' in result['message']
    assert registry.publish_calls == [] and _written(content_store) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('field', 'value', 'named'),
    [
        ('name', 'x' * 10_000, 'appManifest.name'),
        ('description', 'x' * 100_000, 'appManifest.description'),
        ('categories', ['c'] * 1_000, 'appManifest.categories'),
        ('categories', ['x' * 10_000], 'appManifest.categories'),
    ],
    ids=['long-name', 'long-description', 'many-categories', 'long-category'],
)
async def test_add_refuses_a_listing_text_past_its_bound(registry, content_store, field, value, named):
    """The store listing's text is bounded at deploy as a pipe's is, naming the field; nothing is written."""
    conn = _FakeConn()
    data = _app_zip(manifest={'id': 'acme.brandy', 'name': 'Brandy', field: value})

    result = await handle_app_add(conn, _add_request(data=data))

    # Refused naming the field, before any version was allocated or any byte written
    assert result['success'] is False
    assert named in result['message'] and 'cannot be deployed' in result['message']
    assert registry.publish_calls == [] and _written(content_store) == {}


@pytest.mark.asyncio
async def test_add_takes_every_entry_field_the_type_declares(registry, content_store):
    """Lists of strings, a known mode, flags, a settings object and a null (read as left out) all deploy."""
    conn = _FakeConn()
    manifest = {
        'id': 'acme.brandy',
        'name': 'Brandy',
        'description': 'A brand kit',
        'icon': './icon.svg',
        'readme': './README.md',
        # A null reads as left out, as the publish snapshot reads it
        'categories': None,
        'shells': ['oss', 'saas'],
        'mode': 'subscription',
        'requiredPermissions': ['sys.view'],
        'authenticated': False,
        'public': True,
        'contributes': {'configuration': {'title': 'Brandy', 'properties': {}}},
        # Not an entry field: never checked
        'billing': {'plans': 'anything'},
    }

    result = await handle_app_add(conn, _add_request(data=_app_zip(manifest=manifest)))

    assert result['success'] is True, result
    assert registry.publish_calls[0]['metadata']['manifest']['shells'] == ['oss', 'saas']


@pytest.mark.parametrize(
    'flags, expected',
    [
        ({}, (True, True)),
        ({'authenticated': None, 'public': None}, (True, True)),
        ({'authenticated': False, 'public': False}, (False, False)),
        ({'authenticated': True, 'public': True}, (True, True)),
    ],
)
def test_the_snapshot_reads_a_null_flag_as_left_out(flags, expected):
    """A flag the deploy door accepted as null (read as left out) takes the default an omitted flag takes."""
    # A stored manifest carrying the flags as given, snapshotted as the publish row reads it
    entry = {'metadata': {'manifest': {'name': 'Brandy', **flags}}}
    snapshot = manifest_snapshot(entry, {'appId': 'acme.brandy'})
    assert (snapshot['authenticated'], snapshot['public']) == expected


@pytest.mark.asyncio
async def test_publish_refuses_a_version_whose_stored_manifest_no_entry_can_carry(registry, quiet_push):
    """A version deployed before the deploy door checked its manifest is refused at publish, naming the field."""
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private', manifest={'name': 'Brandy', 'shells': 'saas'})
    conn = _FakeConn(teams=_TEAMS)

    result = await handle_deploy_app(conn, _request('publish', version=1, target='@Development'))

    # Refused naming the field; no binding points at the version
    assert result['success'] is False
    assert 'appManifest.shells' in result['message'] and 'cannot be published' in result['message']
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_add_requires_a_developer_id(registry):
    """An org with no developer id owns no namespace and cannot deploy apps.

    The refusal names the ways a user can actually register (Rocket Builder
    or the VS Code extension, the npm CLI verb and both SDK spellings), never
    ``rrext_app developer_register``, a subcommand ``rrext_app`` rejects
    (#2471).
    """
    conn = _FakeConn(developer_id=None)
    result = await handle_app_add(conn, _add_request(data=_app_zip()))
    assert result['success'] is False
    message = result['message']
    assert 'developer id' in message
    assert 'Rocket Builder or the VS Code extension' in message
    assert 'npm CLI' in message
    assert 'rocketride app developer register <id>' in message
    assert 'registerDeveloper(id)' in message
    assert 'register_developer(id)' in message
    assert 'rrext_app' not in message
    assert registry.publish_calls == []


@pytest.mark.asyncio
async def test_add_rejects_oversized_zip_upload(registry, content_store, monkeypatch):
    """The upload cap is measured on the ZIPPED byte count and refused
    before ANY parsing — an over-cap payload never reaches the zip parser,
    the manifest read, the registry, or the store (the payload here is not
    even a valid archive, proving the cap runs first).
    """
    monkeypatch.setattr('ai.account.app_deploy._ZIP_MAX_ZIPPED', 1024)
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=b'\0' * 4096))
    assert result['success'] is False
    assert 'upload cap' in result['message']
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.asyncio
async def test_add_rejects_zip_bomb_on_actual_size(registry, content_store, monkeypatch):
    """The unpacked cap is measured on REAL decompressed bytes, not the
    size the archive declares — a highly-compressible entry over the
    limit is refused before any registry row or file write.
    """
    # 200MB of zeros compresses to a few KB — the classic declared-size lie.
    monkeypatch.setattr('ai.account.app_deploy._ZIP_MAX_UNPACKED', 8 * 1024 * 1024)
    conn = _FakeConn()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('remoteEntry.js', 'x')
        archive.writestr('package.json', json.dumps({'appManifest': {'id': 'acme.brandy', 'name': 'B'}}))
        archive.writestr('bomb.bin', b'\0' * (32 * 1024 * 1024))
    result = await handle_app_add(conn, _add_request(data=buffer.getvalue()))
    assert result['success'] is False
    assert 'unpacks past' in result['message']
    # Nothing was registered and nothing was written.
    assert registry.publish_calls == []
    assert _written(content_store) == {}


@pytest.mark.asyncio
async def test_add_withdraws_stale_pending_reviews(registry, content_store):
    """Deploying a new version WITHDRAWS every other version still in
    'submit' (the queue only ever reviews current work — submit → private,
    history 'withdrawn'); 'ready' and 'rejected' rows are untouched.
    """
    registry.add_version(1, '1.0.0', state='submit')
    registry.add_version(2, '1.1.0', state='ready')
    registry.add_version(3, '1.1.5', state='rejected')
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_app_zip()))
    assert result['success'] is True

    states = {int(v['version']): str(v['state']) for v in registry.versions}
    assert states[1] == 'private'  # withdrawn — was in review, now superseded
    assert states[2] == 'ready'  # approved rows keep serving the store
    assert states[3] == 'rejected'  # terminal rows never move
    assert states[4] == 'private'  # the new row, born draft


@pytest.mark.asyncio
async def test_add_without_review_ladder_promotes_to_ready_after_write(registry, content_store, monkeypatch):
    """Without the review ladder (OSS — the deployer IS the approver) a
    deployment is born 'private' (state omitted) while content is written and
    promoted to 'ready' only after all bytes land.
    """
    from ai.account.file_store import FileStore

    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    publish_kwargs = []
    real_publish = account_singleton.deployments_publish

    async def spy_publish(*args, **kwargs):
        publish_kwargs.append(kwargs)
        return await real_publish(*args, **kwargs)

    states_during_write = []
    real_write = FileStore.write

    async def spy_write(self, path, data):
        states_during_write.append(registry.versions[0]['state'])
        return await real_write(self, path, data)

    monkeypatch.setattr(account_singleton, 'deployments_publish', spy_publish)
    monkeypatch.setattr(FileStore, 'write', spy_write)
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_app_zip()))
    assert result['success'] is True
    assert len(publish_kwargs) == 1 and 'state' not in publish_kwargs[0]
    assert states_during_write and set(states_during_write) == {'private'}
    assert registry.versions[0]['state'] == 'ready'
    assert result['body']['artifact']['state'] == 'ready'


@pytest.mark.asyncio
async def test_add_content_write_failure_without_review_ladder_lands_on_failed(registry, content_store, monkeypatch):
    """With review_ladder=False, a version born 'private' can still transition to 'failed' when content writes fail."""
    from ai.account.file_store import FileStore

    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    real_write = FileStore.write

    async def failing_write(self, path, data):
        if '/source/' in path:
            raise OSError('disk full')
        return await real_write(self, path, data)

    monkeypatch.setattr(FileStore, 'write', failing_write)
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_app_zip()))

    assert result['success'] is False
    assert 'marked failed' in result['message']
    assert registry.versions[0]['state'] == 'failed'
    assert registry.versions[0]['metadata']['build']['status'] == 'failed'
    assert registry.versions[0]['metadata']['build']['endedAt']
    assert _written(content_store) == {}


@pytest.mark.asyncio
async def test_add_holds_the_upload_lease_across_the_content_write(content_store, monkeypatch):
    """The app door keeps its upload lease open while the content is written.

    A peer's restart scan that runs mid-upload (a rolling update on a shared
    store) must leave the row 'private', leased and with its content. After
    the write the row is 'ready' and the lease file is gone.
    """
    import asyncio

    from ai.account.deployment_backend import FileDeploymentBackend
    from ai.account.file_store import FileStore

    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    # The real file backend over the test store, not the in-memory registry fake
    monkeypatch.setattr(account_singleton, '_deployments_backend', None, raising=False)
    writing = asyncio.Event()
    release = asyncio.Event()
    real_write = FileStore.write

    async def blocking_write(self, path, data):
        if '/source/' in path and not release.is_set():
            writing.set()
            await release.wait()
        return await real_write(self, path, data)

    monkeypatch.setattr(FileStore, 'write', blocking_write)
    door = asyncio.create_task(handle_app_add(_FakeConn(), _add_request(data=_app_zip())))
    await asyncio.wait_for(writing.wait(), 5)

    peer = FileDeploymentBackend(Store.instance().raw_store())
    assert await peer.fail_incomplete_deploys('org1', {'userId': 'peer'}) == 0
    rows = await peer.versions('org1', 'acme.brandy')
    assert [r['state'] for r in rows] == ['private']
    assert rows[0].get('uploadLeaseId')
    leases = list((content_store / 'orgs/org1/files/.deployments').glob('.upload-*.lease'))
    assert len(leases) == 1
    assert any('/bundle/' in p for p in _written(content_store))

    release.set()
    result = await asyncio.wait_for(door, 5)
    assert result['success'] is True
    rows = await peer.versions('org1', 'acme.brandy')
    assert [r['state'] for r in rows] == ['ready']
    assert not list((content_store / 'orgs/org1/files/.deployments').glob('.upload-*.lease'))


@pytest.mark.asyncio
async def test_add_app_version_is_package_json_top_level_only(registry, content_store):
    """package.json is the CONTROL-PLANE truth: appVersion comes from its
    top-level ``version``, full stop. The appManifest block is a projection
    (store listing / shell loading) — a stray ``appManifest.version`` can
    never shadow the app's real semver.
    """
    conn = _FakeConn()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('src/App.tsx', 'x')
        archive.writestr(
            'package.json',
            json.dumps(
                {
                    'name': 'brandy',
                    'version': '1.2.0',
                    # Decoy: the projection claims a different version — ignored.
                    'appManifest': {'id': 'acme.brandy', 'name': 'Brandy', 'version': '9.9.9'},
                }
            ),
        )
    result = await handle_app_add(conn, _add_request(data=buffer.getvalue()))
    assert result['success'] is True
    assert registry.publish_calls[0]['artifact']['appVersion'] == '1.2.0'
    assert result['body']['artifact']['appVersion'] == '1.2.0'
    # The stored manifest projection is verbatim — not mutated by the receipt.
    assert registry.publish_calls[0]['metadata']['manifest']['version'] == '9.9.9'


@pytest.mark.asyncio
async def test_add_content_write_failure_flips_row_to_failed(registry, content_store, monkeypatch):
    """A version whose content never fully lands is compensated: partial
    writes are removed and the allocated registry row flips to 'failed'
    (unpublishable, unservable) instead of surviving as a publishable
    no-bytes version.
    """
    from ai.account.file_store import FileStore

    real_write = FileStore.write

    async def failing_write(self, path, data):
        # The bundle write succeeds; the first source write dies — the
        # partial-content shape a mid-flight crash leaves behind.
        if '/source/' in path:
            raise OSError('disk full')
        return await real_write(self, path, data)

    monkeypatch.setattr(FileStore, 'write', failing_write)
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_app_zip()))

    assert result['success'] is False
    assert 'marked failed' in result['message']
    # The allocated row was compensated to 'failed' — never publishable or left queued
    assert registry.versions[0]['state'] == 'failed'
    assert registry.versions[0]['metadata']['build']['status'] == 'failed'
    # The partial bundle write was cleaned up
    assert _written(content_store) == {}


@pytest.mark.asyncio
async def test_add_content_write_failure_reports_unmarked_when_state_flip_fails(registry, content_store, monkeypatch):
    """If set_artifact_state fails during compensation, the reply must not falsely claim 'marked failed';
    if only deployments_set_build fails, the row still flips to 'failed'.
    """
    from ai.account.file_store import FileStore

    async def failing_write(self, path, data):
        raise OSError('disk full')

    async def failing_set_build(*args, **kwargs):
        raise OSError('meta lock failed')

    monkeypatch.setattr(FileStore, 'write', failing_write)
    monkeypatch.setattr(account_singleton, 'deployments_set_build', failing_set_build)
    res_build = await handle_app_add(_FakeConn(), _add_request(data=_app_zip()))
    assert res_build['success'] is False
    assert '(version 1 marked failed)' in res_build['message']
    assert registry.versions[0]['state'] == 'failed'

    async def failing_set_state(*args, **kwargs):
        raise RuntimeError('transition refused')

    monkeypatch.setattr(account_singleton, 'set_artifact_state', failing_set_state)
    res_state = await handle_app_add(_FakeConn(), _add_request(data=_app_zip()))
    assert res_state['success'] is False
    assert 'could not be marked failed: transition refused' in res_state['message']
    assert '(version 2 marked failed)' not in res_state['message']


# =============================================================================
# ADD — workspace-relative layout (metadata.appRoot)
# =============================================================================


def _workspace_zip(app_root='apps/brandy-ui', manifest=None, files=None):
    """An in-memory WORKSPACE-RELATIVE source zip: the app under ``app_root``,
    include extras (e.g. a shared source dir) at their own workspace paths.
    """
    manifest = manifest if manifest is not None else {'id': 'acme.brandy', 'name': 'Brandy'}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(f'{app_root}/src/App.tsx', 'export default () => null')
        archive.writestr(
            f'{app_root}/package.json', json.dumps({'name': 'brandy', 'version': '1.0.0', 'appManifest': manifest})
        )
        for name, content in (files or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_add_workspace_layout_reads_manifest_at_app_root(registry, content_store):
    """With metadata.appRoot the manifest is read from <appRoot>/package.json,
    the tree unpacks verbatim (include extras at their own paths), and appRoot
    itself persists with the caller metadata for the build worker.
    """
    conn = _FakeConn()
    data = _workspace_zip(files={'apps/shared/src/util.ts': 'export const u = 1'})
    result = await handle_app_add(
        conn,
        _add_request(data=data, metadata={'projectId': 'wc-1', 'appRoot': 'apps/brandy-ui'}),
    )
    assert result['success'] is True

    # The manifest came from the nested package.json, and appRoot persisted
    call = registry.publish_calls[0]
    assert call['metadata']['manifest']['id'] == 'brandy'  # the slug; the prefix is never stored
    assert 'publisher' not in call['metadata']['manifest']
    assert call['metadata']['appRoot'] == 'apps/brandy-ui'

    # The workspace tree unpacked AS-IS — relative references between the app
    # and its include extras survive because nothing was re-rooted
    writes = _written(content_store)
    home = 'orgs/org1/files/.deployments/acme.brandy/v000001-shanew00'
    assert writes[f'{home}/source/apps/brandy-ui/src/App.tsx'] == b'export default () => null'
    assert writes[f'{home}/source/apps/shared/src/util.ts'] == b'export const u = 1'


@pytest.mark.asyncio
async def test_add_workspace_layout_missing_manifest_names_the_path(registry, content_store):
    """A wrong appRoot names the exact package.json path it looked for."""
    conn = _FakeConn()
    result = await handle_app_add(
        conn,
        _add_request(data=_workspace_zip(), metadata={'appRoot': 'apps/ghost'}),
    )
    assert result['success'] is False
    assert 'apps/ghost/package.json' in result['message']
    assert registry.publish_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'app_root',
    ['/apps/brandy-ui', 'apps/brandy-ui/', 'apps/../secrets', 'apps/./brandy-ui', 'apps\\brandy-ui', 'C:/apps'],
)
async def test_add_rejects_unsafe_app_root(registry, content_store, app_root):
    """The appRoot value is guarded like a zip entry — absolute paths,
    traversal, dot segments, backslashes, and drive letters are refused
    before any read.
    """
    conn = _FakeConn()
    result = await handle_app_add(conn, _add_request(data=_workspace_zip(), metadata={'appRoot': app_root}))
    assert result['success'] is False
    assert 'unsafe' in result['message']
    assert registry.publish_calls == []


# =============================================================================
# PUBLISH — bind a deployment to an audience (user | team | public)
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('version', ['1.0.0', True, False])
async def test_publish_requires_registry_version_int(registry, version):
    """Publishing rejects a missing, non-int, or bool version (semver is display-only, and True != 1)."""
    registry.add_version(1, '1.0.0')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=version, target='@Development'))
    assert result['success'] is False
    assert 'version' in result['message']


@pytest.mark.asyncio
@pytest.mark.parametrize('version', [True, False])
@pytest.mark.parametrize(
    ('sub', 'extra', 'refusal'),
    [
        ('submit', {}, 'version (registry version number) is required'),
        ('withdraw', {}, 'version (registry version number) is required'),
        ('build_log', {}, 'version (registry version number) is required'),
        ('reply', {'message': 'hello'}, 'version must be a registry version integer when given'),
    ],
)
async def test_review_verbs_refuse_a_bool_version(registry, quiet_push, sub, extra, refusal, version):
    """Submit, withdraw, reply and build_log refuse a bool version: True would read as version 1."""
    registry.add_version(1, '1.0.0', publisher_id='u1', state='submit')
    # The developer org calls, so the refusal can only come from the version check
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')
    result = await handle_deploy_app(dev, _request(sub, version=version, **extra))
    assert result['success'] is False
    assert refusal in result['message']
    assert registry.versions[0]['state'] == 'submit'
    assert registry.history == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'target', ['@nope', '=team/ghost', '@org', '=org/org1', 'Development', 't1', '@spec', '=user/someone-else', '']
)
async def test_publish_rejects_unknown_targets(registry, target):
    """Non-member teams, bare words (a bare team id too), the org rung (not served yet), @spec and another user's space are refused."""
    registry.add_version(1, '1.0.0')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target=target))
    assert result['success'] is False
    assert registry.set_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('target', 'message'),
    [
        ('@team/Development', '@team/ is retired: publish to @<name> or =team/<tid>'),
        ('@team/t1', '@team/ is retired: publish to @<name> or =team/<tid>'),
        ('@user', '@user is retired: publish to @me'),
    ],
)
async def test_the_retired_spellings_are_refused_naming_their_replacement(registry, target, message):
    """Plan 11.1 B43: neither retired spelling publishes, and each says what to write instead."""
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    for sub in ('publish', 'disable', 'remove'):
        result = await handle_deploy_app(conn, _request(sub, version=1, target=target))
        assert result['success'] is False and message in result['message'], (sub, result)
    assert registry.set_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['@org', '@ORG', '=org/org1'])
async def test_the_org_rung_is_published_disabled_and_removed_by_org_admins_only(registry, quiet_push, target):
    """C.35: an org admin publishes to the org's audience; a member is refused on every verb; another org never."""
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    member = _FakeConn(teams=_TEAMS)
    for sub in ('publish', 'disable', 'remove'):
        result = await handle_deploy_app(member, _request(sub, version=1, target=target))
        assert result['success'] is False and 'org admins' in result['message'], (sub, result)
    assert registry.set_calls == []

    admin = _FakeConn(teams=_TEAMS)
    admin._account_info.organization['permissions'] = ['org.admin']
    result = await handle_deploy_app(admin, _request('publish', version=1, target=target))
    assert result['success'] is True
    assert registry.set_calls[0]['audience'] == {'type': 'org', 'id': 'org1', 'name': ''}
    result = await handle_deploy_app(admin, _request('publish', version=1, target='=org/another'))
    assert result['success'] is False and 'active organization' in result['message']


@pytest.mark.asyncio
async def test_an_org_app_is_on_every_members_desktop(registry):
    """C.35: the org's publication serves every member, on their desktop, under a user and team pin."""
    registry.add_version(1, '1.0.0', state='private')
    registry.seed_publish({'type': 'org', 'id': 'org1'}, 1)
    for user_id, teams in (('u1', ['t1']), ('someone-else', [])):
        (entry,) = await resolve_app_pins('org1', user_id, teams)
        assert (entry['rung'], entry['onDesktop'], entry['public'], entry['registryVersion']) == ('org', True, False, 1)
    # A team pin of the same app is more specific than the org's
    registry.add_version(2, '1.1.0', state='private')
    registry.seed_publish({'type': 'team', 'id': 't1'}, 2)
    assert (await resolve_app_pins('org1', 'u1', ['t1']))[0]['registryVersion'] == 2
    assert (await resolve_app_pins('org1', 'u2', []))[0]['registryVersion'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['@Development', '@development', '@DEVELOPMENT', '=team/t1'])
async def test_a_team_publishes_by_name_in_any_case_or_by_its_audience(registry, quiet_push, target):
    """A person types a name; a client passes a row's audience back unchanged: one team, one stored audience."""
    registry.add_version(1, '1.0.0', publisher_id='someone-else', state='private')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target=target))
    assert result['success'] is True
    assert registry.set_calls[0]['audience'] == {'type': 'team', 'id': 't1', 'name': 'Development'}


@pytest.mark.asyncio
async def test_the_callers_own_audience_is_its_personal_space(registry, quiet_push):
    """``=user/<uid>`` (a pin's audience passed back) publishes to the caller's own space, as ``@me`` does."""
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target='=user/u1'))
    assert result['success'] is True
    assert registry.set_calls[0]['audience'] == {'type': 'user', 'id': 'u1', 'name': 'User One'}


@pytest.mark.asyncio
async def test_publish_user_blocked_without_entitlement(registry, quiet_push):
    """A user cannot publish a version to themselves that they cannot reach."""
    registry.add_version(1, '1.0.0', publisher_id='someone-else')

    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert result['success'] is False
    assert 'Not entitled' in result['message']
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_publish_user_allowed_for_deployer(registry, quiet_push):
    """The developer self-publish flow: deploying a version entitles you to publish it."""
    registry.add_version(1, '1.0.0', publisher_id='u1')

    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert result['success'] is True
    row = result['body']['publish']
    # The binding is a pure pointer born 'enabled' — publish-and-go, no approval
    assert (row['audience'], row['state']) == (AUD_USER, 'enabled')
    # The manifest snapshot rode along from the entry's metadata
    assert registry.set_calls[0]['snapshot']['name'] == 'Brandy'
    # The audience the backend received is self-describing: the resolver
    # stamped the display name the history row will store verbatim, and no
    # handle (a handle is composed for each reader).
    sent = registry.set_calls[0]['audience']
    assert sent == {'type': 'user', 'id': 'u1', 'name': 'User One'}
    # The acting user's manifest is refreshed (data + signal)
    assert quiet_push == [{'user_id': 'u1', 'source': 'app-publish'}]


@pytest.mark.asyncio
async def test_publish_team_with_the_app_publish_permission(registry, quiet_push):
    """A member who holds app.publish on the team publishes to it; the binding is born 'enabled'.

    Internal (team and @me) bindings accept any internal-eligible deployment,
    including one still 'private' (not yet submitted for review).
    """
    registry.add_version(1, '1.0.0', publisher_id='someone-else', state='private')

    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target='@Development'))

    assert result['success'] is True
    assert result['body']['publish']['state'] == 'enabled'
    # The team NAME was dereferenced at resolution — the history row never
    # needs a second lookup to say which team.
    sent = registry.set_calls[0]['audience']
    assert sent == {'type': 'team', 'id': 't1', 'name': 'Development'}


@pytest.mark.asyncio
async def test_publish_team_membership_without_app_publish_is_refused(registry, quiet_push):
    """Membership alone does not publish to a team: the member must hold app.publish on it."""
    registry.add_version(1, '1.0.0', publisher_id='someone-else', state='private')

    # The same team as _TEAMS, the caller a member of it with no permission
    conn = _FakeConn(teams=[{'id': 't1', 'name': 'Development', 'permissions': []}])
    result = await handle_deploy_app(conn, _request('publish', version=1, target='@Development'))

    assert result['success'] is False
    assert "'app.publish'" in result['message']
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_public_publish_requires_dev_org_and_ready_deployment(registry, quiet_push):
    """A public binding needs a registered developer org AND an approved
    ('ready') deployment. The review state lives on the deployment: a fresh
    'private' version cannot go public until it is submitted and approved.
    """
    # A freshly-deployed app is deployment-state 'private' (not yet reviewed).
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')

    # No developerId on the org — no namespace is owned, so nothing publishes
    plain = _FakeConn(teams=_TEAMS, developer_id=None)
    refused = await handle_deploy_app(plain, _request('publish', version=1, target='@public'))
    assert refused['success'] is False
    assert 'developer' in refused['message']

    # Developer org, but the deployment is not yet approved — public refused.
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')
    unapproved = await handle_deploy_app(dev, _request('publish', version=1, target='@public'))
    assert unapproved['success'] is False
    assert 'not approved for the store' in unapproved['message']

    # Once the deployment is 'ready' (approved), the public binding is created.
    registry.versions[0]['state'] = 'ready'
    result = await handle_deploy_app(dev, _request('publish', version=1, target='@public'))
    assert result['success'] is True
    assert result['body']['publish']['state'] == 'enabled'


@pytest.mark.asyncio
async def test_public_publish_without_review_ladder_skips_ready_gate(registry, quiet_push, monkeypatch):
    """Without the review ladder (OSS) @public publishes directly — no
    approval step exists. The 'failed'/built gates still apply: a version
    with no servable build never reaches any rung.
    """
    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    registry.add_version(2, '1.1.0', publisher_id='u1', state='failed')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    # An unapproved ('private') deployment publishes straight to the store.
    result = await handle_deploy_app(dev, _request('publish', version=1, target='@public'))
    assert result['success'] is True
    assert result['body']['publish']['state'] == 'enabled'

    # A failed deployment is still refused — no ladder does not mean no gates.
    refused = await handle_deploy_app(dev, _request('publish', version=2, target='@public'))
    assert refused['success'] is False


@pytest.mark.asyncio
async def test_submit_is_latest_only(registry, quiet_push):
    """Only the NEWEST non-'failed' version may enter review — review
    tracks current work; older code that should ship is deployed again
    (new review = new version). A 'failed' newest row never shadows the
    real newest.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    registry.add_version(2, '1.1.0', publisher_id='u1', state='private')
    registry.add_version(3, '1.2.0', publisher_id='u1', state='failed')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    refused = await handle_deploy_app(dev, _request('submit', version=1))
    assert refused['success'] is False
    assert 'newest' in refused['message']
    assert registry.versions[0]['state'] == 'private'  # nothing moved

    # v2 is the newest LIVE version — the failed v3 does not shadow it.
    result = await handle_deploy_app(dev, _request('submit', version=2))
    assert result['success'] is True
    assert registry.versions[1]['state'] == 'submit'


@pytest.mark.asyncio
async def test_submit_and_withdraw_take_a_pipe_whose_json_carries_no_kind(registry, quiet_push):
    """A pipe's JSON has no kind (the backend defaults it to 'pipe'): it walks the ladder like an app (plan S8), with no BUILT gate.

    The bare id names the caller's own pipe, read under its full name acme.proj-1 (plan 2.1).
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', kind=None, state='private', build=None)
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    result = await handle_deploy_app(dev, _request('submit', version=1, appId='proj-1'))
    assert result['success'] is True, result
    assert registry.versions[0]['state'] == 'submit'

    result = await handle_deploy_app(dev, _request('withdraw', version=1, appId='proj-1'))
    assert result['success'] is True, result
    assert registry.versions[0]['state'] == 'private'


@pytest.mark.asyncio
async def test_submit_refuses_inflight_upload_and_ladderless_private(registry, quiet_push, monkeypatch):
    from ai.account.app_deploy import _UPLOADING_VERSIONS

    registry.add_version(1, '1.0.0', publisher_id='u1', kind='node', state='private', build=None)
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')
    # The upload marks the version under the registry name (cmd_deploy's _registry_id)
    key = ('org1', 'acme.proj-1', 1)
    _UPLOADING_VERSIONS.add(key)
    try:
        refused = await handle_deploy_app(dev, _request('submit', version=1, appId='proj-1'))
        assert refused['success'] is False and 'still uploading' in refused['message']
    finally:
        _UPLOADING_VERSIONS.discard(key)
    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    refused = await handle_deploy_app(dev, _request('submit', version=1, appId='proj-1'))
    assert refused['success'] is False and 'not ready to submit' in refused['message']


@pytest.mark.asyncio
async def test_withdraw_cancels_a_pending_review(registry, quiet_push):
    """The developer's own cancel: withdraw flips submit -> private (back to
    draft, out of the admin queue). Only 'submit' withdraws — every other
    state is refused with the version's actual state named — and only the
    developer org may do it.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', state='submit')
    registry.add_version(2, '1.1.0', publisher_id='u1', state='ready')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    result = await handle_deploy_app(dev, _request('withdraw', version=1))
    assert result['success'] is True
    assert result['body']['artifact']['state'] == 'private'
    assert registry.versions[0]['state'] == 'private'

    # A version not in review is refused, naming its actual state.
    refused = await handle_deploy_app(dev, _request('withdraw', version=2))
    assert refused['success'] is False
    assert 'not in review' in refused['message']
    assert registry.versions[1]['state'] == 'ready'

    # Only the developer namespace owner may withdraw.
    registry.versions[0]['state'] = 'submit'
    outsider = _FakeConn(teams=_TEAMS, developer_id='evil')
    blocked = await handle_deploy_app(outsider, _request('withdraw', version=1))
    assert blocked['success'] is False


@pytest.mark.asyncio
async def test_reply_appends_a_developer_thread_row(registry):
    """The developer half of the review conversation: reply writes ONE
    'reply' history row under the home org with side 'developer', version
    unstamped unless given. No state moves, no broadcast.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', state='submit')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    result = await handle_deploy_app(dev, _request('reply', message='On it - fix coming'))
    assert result['success'] is True
    assert result['body'] == {'replied': True, 'appId': 'acme.brandy'}
    assert len(registry.history) == 1
    row = registry.history[0]
    assert row['orgId'] == 'org1'
    assert row['projectId'] == 'acme.brandy'
    assert row['action'] == 'reply'
    assert row['version'] is None
    assert row['data'] == {'side': 'developer', 'message': 'On it - fix coming'}
    assert row['actor']['userId'] == 'u1'
    assert registry.versions[0]['state'] == 'submit'  # nothing moved

    # The version-stamped variant records the registry int on the row.
    versioned = await handle_deploy_app(dev, _request('reply', message='About v1', version=1))
    assert versioned['success'] is True
    assert registry.history[1]['version'] == 1


@pytest.mark.asyncio
async def test_reply_works_before_any_deploy(registry):
    """An empty rail still accepts a reply — the developer may open the
    conversation before the first submission (home-org resolution falls
    back to the caller org); only the namespace gate applies.
    """
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    result = await handle_deploy_app(dev, _request('reply', message='Question before I submit'))
    assert result['success'] is True
    assert len(registry.history) == 1
    assert registry.history[0]['data']['side'] == 'developer'


@pytest.mark.asyncio
async def test_reply_validates_message_and_gates(registry):
    """Refusals: empty/whitespace message, over-cap message, non-int
    version, foreign namespace, unregistered developer — and the history
    stream stays EMPTY on every refusal.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', state='submit')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    empty = await handle_deploy_app(dev, _request('reply', message='   '))
    assert empty['success'] is False
    assert 'message is required' in empty['message']

    over = await handle_deploy_app(dev, _request('reply', message='x' * (_REPLY_MAX_CHARS + 1)))
    assert over['success'] is False
    assert str(_REPLY_MAX_CHARS) in over['message']

    badver = await handle_deploy_app(dev, _request('reply', message='hi', version='1'))
    assert badver['success'] is False
    assert 'registry version' in badver['message']

    # Outside the caller org's developer namespace.
    outsider = _FakeConn(teams=_TEAMS, developer_id='evil')
    foreign = await handle_deploy_app(outsider, _request('reply', message='hi'))
    assert foreign['success'] is False
    assert 'namespace' in foreign['message']

    # No developer id registered at all.
    unregistered = _FakeConn(teams=_TEAMS, developer_id=None)
    blocked = await handle_deploy_app(unregistered, _request('reply', message='hi'))
    assert blocked['success'] is False
    assert 'developer id' in blocked['message']

    assert registry.history == []


@pytest.mark.asyncio
async def test_build_log_serves_the_stored_log(registry, content_store):
    """build_log reads the durable build.log beside the version's artifacts
    (developer-org only); a version with no log answers '' — a normal
    answer, not an error — and an unknown version is refused.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private', build='failed')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    # Seed the log where the worker writes it: the artifactPath minus .json.
    content_root = 'orgs/org1/files/.deployments/acme.brandy/v000001-fakesha1'
    await Store.instance()._store.write_bytes(
        f'{content_root}/build.log', b'== install ==\n$ pnpm install\n\n== failed (install) ==\n[install] exit 1'
    )

    result = await handle_deploy_app(dev, _request('build_log', version=1))
    assert result['success'] is True
    assert result['body']['appId'] == 'acme.brandy'
    assert result['body']['version'] == 1
    assert '== failed (install) ==' in result['body']['log']

    # Missing log file = empty log, not an error.
    registry.add_version(2, '1.1.0', publisher_id='u1', state='private')
    empty = await handle_deploy_app(dev, _request('build_log', version=2))
    assert empty['success'] is True
    assert empty['body']['log'] == ''

    # Unknown version is refused by name.
    missing = await handle_deploy_app(dev, _request('build_log', version=9))
    assert missing['success'] is False
    assert 'no registry version 9' in missing['message']

    # Version must be an int.
    badver = await handle_deploy_app(dev, _request('build_log', version='1'))
    assert badver['success'] is False


@pytest.mark.asyncio
async def test_submit_flips_the_deployment_into_review(registry, quiet_push):
    """The 'Submit for review' verb flips the DEPLOYMENT private -> submit."""
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    result = await handle_deploy_app(dev, _request('submit', version=1))
    assert result['success'] is True
    assert result['body']['artifact']['state'] == 'submit'
    assert registry.versions[0]['state'] == 'submit'

    # Only the developer namespace owner may submit.
    outsider = _FakeConn(teams=_TEAMS, developer_id='evil')
    refused = await handle_deploy_app(outsider, _request('submit', version=1))
    assert refused['success'] is False


class _EventConn:
    """Receiving-side connection fake for review-state push targeting."""

    def __init__(self, org_id='', perms=None, auth='rr_session'):
        self._account_info = SimpleNamespace(
            userId='u-recv',
            auth=auth,
            organization={'id': org_id} if org_id else None,
            sysPermissions=perms or [],
        )
        self.events = []

    async def send_event(self, name, body=None):
        """Record every push so the test asserts exact delivery."""
        self.events.append((name, body))


@pytest.mark.asyncio
async def test_review_transitions_push_both_signals(registry, quiet_push, monkeypatch):
    """submit/withdraw push the org-scoped rail invalidation AND the typed
    app:statusChanged event — delivered to EVERY connection of the owning org
    and to cross-org reviewers (sys.app/sys.admin), never to strangers — and
    drop the app's server-side serving verdicts (#2461).
    """
    import ai.modules.shell.shell as shell_mod

    invalidated = []
    monkeypatch.setattr(shell_mod, 'invalidate_app_serving', invalidated.append)
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    broadcasts = []

    async def broadcast_server_event(event_type, message, org_id=None, user_id=None):
        broadcasts.append((message['event'], message['body'], org_id))

    owner = _EventConn(org_id='org1')
    reviewer = _EventConn(org_id='other-org', perms=['sys.app'])
    stranger = _EventConn(org_id='other-org')
    member = _EventConn(org_id='org1', auth='rr_scoped_pat')
    dev._server = SimpleNamespace(
        broadcast_server_event=broadcast_server_event,
        _connections={'a': owner, 'b': reviewer, 'c': stranger, 'd': member},
    )

    result = await handle_deploy_app(dev, _request('submit', version=1))
    assert result['success'] is True
    # Signal 1: the org-scoped apaevt_deploy invalidation.
    assert broadcasts == [
        (
            'apaevt_deploy',
            {'orgId': 'org1', 'teamId': '', 'audience': '', 'projectId': 'acme.brandy', 'action': 'submit'},
            'org1',
        )
    ]
    # Signal 2: the typed status push — owner org + reviewer only.
    submit_body = {'appId': 'acme.brandy', 'version': 1, 'status': 'submit'}
    assert owner.events == [('app:statusChanged', submit_body)]
    assert reviewer.events == [('app:statusChanged', submit_body)]
    assert stranger.events == []
    assert member.events == [('app:statusChanged', submit_body)]

    # Withdraw pushes the same pair with the returned-to-draft state.
    broadcasts.clear()
    owner.events.clear()
    reviewer.events.clear()
    member.events.clear()
    result = await handle_deploy_app(dev, _request('withdraw', version=1))
    assert result['success'] is True
    assert broadcasts == [
        (
            'apaevt_deploy',
            {'orgId': 'org1', 'teamId': '', 'audience': '', 'projectId': 'acme.brandy', 'action': 'private'},
            'org1',
        )
    ]
    withdraw_body = {'appId': 'acme.brandy', 'version': 1, 'status': 'private'}
    assert owner.events == [('app:statusChanged', withdraw_body)]
    assert reviewer.events == [('app:statusChanged', withdraw_body)]
    assert stranger.events == []
    assert member.events == [('app:statusChanged', withdraw_body)]
    assert invalidated == ['acme.brandy', 'acme.brandy']


@pytest.mark.asyncio
async def test_publish_blocked_outside_developer_namespace(registry, quiet_push):
    """On its own developer rail, an org can only publish app ids inside its
    own developer namespace — to ANY audience. An app id of another org's
    namespace on an org's own developer rail cannot be bound, because
    acme.brandy is not in the 'evil' namespace. (A user or team
    version-selector pin of a visible app is a different path and is not what
    this test covers.)
    """
    registry.add_version(1, '9.9.9', publisher_id='u1', state='ready')
    attacker = _FakeConn(teams=_TEAMS, developer_id='evil')

    # Every audience is refused — public, team, and self alike.
    for target in ('@public', '@Development', '@me'):
        refused = await handle_deploy_app(attacker, _request('publish', version=1, target=target))
        assert refused['success'] is False
        assert 'namespace' in refused['message'], target
    # Nothing was ever bound.
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_publish_allowed_inside_own_namespace(registry, quiet_push):
    """The guarantee never blocks the owner: acme may publish acme.brandy."""
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready')
    registry.add_version(2, '2.0.0', publisher_id='u1', state='ready')
    owner = _FakeConn(teams=_TEAMS, developer_id='acme')

    result = await handle_deploy_app(owner, _request('publish', version=2, target='@public'))
    assert result['success'] is True


@pytest.mark.asyncio
async def test_publish_failed_artifact_never_publishes(registry, quiet_push):
    """A 'failed' artifact is unpublishable to ANY audience."""
    registry.add_version(1, '1.0.0', publisher_id='u1', state='failed')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target='@Development'))
    assert result['success'] is False
    assert 'failed processing' in result['message']


# =============================================================================
# WHERE — the caller-visible reverse index
# =============================================================================


@pytest.mark.asyncio
async def test_where_lists_visible_rows_with_deployment_states(registry):
    """The reverse index shows the caller's user/team bindings + the public
    binding; each pin's ``state`` is the bound DEPLOYMENT's review state.
    """
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '1.1.0', state='submit')
    registry.seed_publish(AUD_USER, 1)
    registry.seed_publish(AUD_TEAM, 2)
    registry.seed_publish(AUD_PUBLIC, 2)
    registry.seed_publish({'type': 'user', 'id': 'someone-else'}, 2)  # invisible

    conn = _FakeConn(teams=_TEAMS)  # developer of acme.brandy -> sees all states
    result = await handle_deploy_app(conn, _request('where'))

    pins = {(p['rung'], p['handle'], p['audience'], p['version'], p['state']) for p in result['body']['pins']}
    # The handle is composed for this reader (their own space reads '@me', a
    # team by its name); the audience is the publish/remove target a client
    # passes back unchanged
    assert pins == {
        ('personal', '@me', '=user/u1', 1, 'ready'),
        ('team', '@Development', '=team/t1', 2, 'submit'),
        ('public', '@public', '@public', 2, 'submit'),
    }


@pytest.mark.asyncio
async def test_where_marks_serving_and_why_not(registry):
    """#2461: each pin says whether a browser is actually served, and if not
    why — the same gate the manifest walk applies. A disabled binding stays
    listed (republishing revives it) but reads as not serving.
    """
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '1.1.0', state='ready', build='building')
    registry.seed_publish(AUD_USER, 1)
    registry.seed_publish(AUD_TEAM, 2)
    registry.seed_publish(AUD_PUBLIC, 1)
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['state'] = 'disabled'

    result = await handle_deploy_app(_FakeConn(teams=_TEAMS), _request('where'))

    by_rung = {p['rung']: p for p in result['body']['pins']}
    assert {k: by_rung['personal'][k] for k in ('enabled', 'serving', 'reason')} == {
        'enabled': True,
        'serving': True,
        'reason': '',
    }
    assert {k: by_rung['team'][k] for k in ('enabled', 'serving', 'reason')} == {
        'enabled': True,
        'serving': False,
        'reason': 'building',
    }
    assert {k: by_rung['public'][k] for k in ('enabled', 'serving', 'reason')} == {
        'enabled': False,
        'serving': False,
        'reason': 'disabled',
    }


@pytest.mark.asyncio
async def test_where_serves_you_follows_precedence(registry):
    """The ``servesYou`` pin is the one the caller's own resolution picks: the
    most specific SERVING audience. Disabling it hands the caller the next one.
    """
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '2.0.0', state='ready')
    registry.seed_publish(AUD_USER, 1)
    registry.seed_publish(AUD_PUBLIC, 2)
    conn = _FakeConn(teams=_TEAMS)

    pins = (await handle_deploy_app(conn, _request('where')))['body']['pins']
    assert [p['rung'] for p in pins if p['servesYou']] == ['personal']

    registry.publishes[('acme.brandy', registry._key(AUD_USER))]['state'] = 'disabled'
    pins = (await handle_deploy_app(conn, _request('where')))['body']['pins']
    assert [p['rung'] for p in pins if p['servesYou']] == ['public']
    rail = (await handle_deploy_app(conn, _request('versions')))['body']['versions']
    assert {r['registryVersion']: r['rungs'] for r in rail} == {2: ['public'], 1: []}


@pytest.mark.asyncio
async def test_other_org_versions_hides_versions_only_visible_through_disabled_rows(registry):
    """Another org's version selector returns only enabled caller-visible versions with their audiences."""
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '2.0.0', state='ready')
    other_user = {'type': 'user', 'id': 'u2'}
    registry.seed_publish(AUD_PUBLIC, 2)
    registry.seed_publish(other_user, 1)
    registry.publishes[('acme.brandy', registry._key(other_user))]['state'] = 'disabled'

    other_conn = _FakeConn(user_id='u2', org_id='org2', teams=[])
    rail = (await handle_deploy_app(other_conn, _request('versions')))['body']['versions']

    assert [r['registryVersion'] for r in rail] == [2]
    assert rail[0]['rungs'] == ['public']


@pytest.mark.asyncio
async def test_where_and_the_version_chips_read_a_pipes_rows(registry):
    """A pipe's publish rows read as an app's (plan 10.1): ``where`` lists them
    under the pipe gate (no build step, so an unbuilt pipe version serves; the
    store needs 'ready'), and the version chips name the audiences.
    """
    registry.add_version(1, '', kind='pipe', state='ready', build=None)
    registry.add_version(2, '', kind='pipe', state='submit', build=None)
    registry.seed_publish(AUD_USER, 2)
    registry.seed_publish(AUD_PUBLIC, 1)
    conn = _FakeConn(teams=_TEAMS)

    pins = {p['rung']: p for p in (await handle_deploy_app(conn, _request('where')))['body']['pins']}
    assert {rung: (p['version'], p['serving'], p['reason']) for rung, p in pins.items()} == {
        'personal': (2, True, ''),
        'public': (1, True, ''),
    }

    rail = (await handle_deploy_app(conn, _request('versions')))['body']['versions']
    assert {r['registryVersion']: r['rungs'] for r in rail} == {2: ['user'], 1: ['public']}

    # The store row of a version that left review the wrong way stops serving
    registry.versions[0]['state'] = 'rejected'
    pins = {p['rung']: p for p in (await handle_deploy_app(conn, _request('where')))['body']['pins']}
    assert (pins['public']['serving'], pins['public']['reason']) == (False, 'rejected')


@pytest.mark.asyncio
@pytest.mark.parametrize('build, reason', [('failed', 'build-failed'), ('seeding', 'building')])
async def test_where_shows_no_pipe_rung_on_an_incomplete_seed_as_serving(registry, build, reason):
    """A rung left on a seeded version whose files were not all stored serves nothing, as a run finds:
    ``where`` says so, and the next rung is the one that serves the caller.
    """
    registry.add_version(1, '', kind='pipe', state='ready', build=build)
    registry.add_version(2, '', kind='pipe', state='ready', build='ok')
    registry.add_version(3, '', kind='pipe', state='ready', build=None)
    registry.seed_publish(AUD_USER, 1)
    registry.seed_publish(AUD_TEAM, 3)
    registry.seed_publish(AUD_PUBLIC, 2)
    conn = _FakeConn(teams=_TEAMS)

    pins = {p['rung']: p for p in (await handle_deploy_app(conn, _request('where')))['body']['pins']}
    assert {rung: (p['version'], p['serving'], p['reason']) for rung, p in pins.items()} == {
        'personal': (1, False, reason),
        'team': (3, True, ''),
        'public': (2, True, ''),
    }
    assert [rung for rung, p in pins.items() if p['servesYou']] == ['team']


@pytest.mark.asyncio
@pytest.mark.parametrize('order', [['t1', 't2'], ['t2', 't1']])
async def test_where_serves_you_on_a_pipes_first_team_in_the_callers_team_order(registry, order):
    """Two teams serve a pipe: the team pin that serves the caller is the FIRST team in their team
    order, as the pipe resolver probes it (pipe_deploy.resolve_pins), whatever order the rows were
    published in.
    """
    registry.add_version(1, '', kind='pipe', state='ready', build=None)
    registry.add_version(2, '', kind='pipe', state='ready', build=None)
    registry.seed_publish({'type': 'team', 'id': 't1'}, 1)
    registry.seed_publish({'type': 'team', 'id': 't2'}, 2)
    conn = _FakeConn(teams=[{'id': 't1', 'name': 'Development'}, {'id': 't2', 'name': 'QA'}])
    conn._account_info.teamOrder = order

    # Team t1 is on version 1, team t2 on version 2
    pins = (await handle_deploy_app(conn, _request('where')))['body']['pins']
    assert [p['version'] for p in pins if p['servesYou']] == [int(order[0][1])]


def test_publish_block_of_is_the_one_publish_gate():
    """THE publish gate both doors apply (the pipe door to the store only)."""
    approved = 'not approved for the store yet'
    # A review-ladder server: the store takes only 'ready'
    assert publish_block_of('acme.p', 3, 'ready', True, True) == ''
    for state in ('private', 'submit', 'rejected', 'failed'):
        assert approved in publish_block_of('acme.p', 3, state, True, True)
    # No ladder, or an internal audience: anything but a failed version
    for public, ladder in ((True, False), (False, True), (False, False)):
        assert publish_block_of('acme.p', 3, 'private', public, ladder) == ''
        assert 'failed processing' in publish_block_of('acme.p', 3, 'failed', public, ladder)


@pytest.mark.asyncio
async def test_where_serves_you_matches_resolver_across_two_teams(registry):
    """Two team pins on different versions: exactly one serves the caller,
    and it is the version the manifest walk actually hands them.
    """
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '2.0.0', state='ready')
    teams = [{'id': 't1', 'name': 'Development'}, {'id': 't2', 'name': 'QA'}]
    registry.seed_publish({'type': 'team', 'id': 't1'}, 1)
    registry.seed_publish({'type': 'team', 'id': 't2'}, 2)

    pins = (await handle_deploy_app(_FakeConn(teams=teams), _request('where')))['body']['pins']
    resolved = await resolve_app_pins('org1', 'u1', ['t1', 't2'])

    winners = [p for p in pins if p['servesYou']]
    assert len(winners) == 1
    assert winners[0]['version'] == resolved[0]['registryVersion']


@pytest.mark.asyncio
async def test_where_serves_you_ignores_permissions_where_serving_does(registry, monkeypatch):
    """OSS never enforces requiredPermissions (open serving, no catalog gate),
    so a gated app still serves the caller — servesYou must say so rather
    than "you wouldn't get any published version".
    """
    monkeypatch.setattr(account_singleton, 'capabilities', ('oss',), raising=False)
    registry.add_version(1, '1.0.0', state='ready')
    registry.seed_publish(AUD_PUBLIC, 1)
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']['requiredPermissions'] = ['app.finance']

    pins = (await handle_deploy_app(_FakeConn(teams=_TEAMS), _request('where')))['body']['pins']

    assert (pins[0]['serving'], pins[0]['servesYou']) == (True, True)


@pytest.mark.asyncio
async def test_where_serves_you_gates_the_winner_on_saas(registry, monkeypatch):
    """SaaS resolves the WINNER first and the catalog then drops it when the
    caller lacks its requiredPermissions — a less specific pin is never
    handed out instead. servesYou mirrors that: a gated @me hides the team
    pin's version too; holding the permission serves @me.
    """
    monkeypatch.setattr(account_singleton, 'capabilities', ('saas',), raising=False)
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '2.0.0', state='ready')
    registry.seed_publish(AUD_TEAM, 1)
    registry.seed_publish(AUD_USER, 2)
    registry.publishes[('acme.brandy', registry._key(AUD_USER))]['snapshot']['requiredPermissions'] = ['app.finance']
    conn = _FakeConn(teams=_TEAMS)

    pins = (await handle_deploy_app(conn, _request('where')))['body']['pins']
    assert [p['rung'] for p in pins if p['servesYou']] == []

    conn._account_info.sysPermissions = ['app.finance']
    pins = (await handle_deploy_app(conn, _request('where')))['body']['pins']
    assert [p['rung'] for p in pins if p['servesYou']] == ['personal']


# =============================================================================
# DISABLE / REMOVE — audience state flips
# =============================================================================


@pytest.mark.asyncio
async def test_disable_flips_the_audience_row(registry):
    """disable/remove resolve the target audience and flip its row state."""
    registry.add_version(1, '1.0.0')
    registry.seed_publish(AUD_TEAM, 1)

    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('disable', target='@Development'))
    assert result['success'] is True
    assert result['body']['publish']['state'] == 'disabled'


@pytest.mark.asyncio
async def test_publish_disable_remove_push_the_rail_invalidation(registry, quiet_push, monkeypatch):
    """#2461: every binding change pushes the org-scoped apaevt_deploy, so
    every open App Builder (not only the actor's) re-fetches, and the
    server's serving cache for the app is dropped on the same signal.
    """
    import ai.modules.shell.shell as shell_mod

    invalidated = []
    monkeypatch.setattr(shell_mod, 'invalidate_app_serving', invalidated.append)
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')
    broadcasts = []

    async def broadcast_server_event(event_type, message, org_id=None, user_id=None):
        broadcasts.append((message['event'], message['body']['projectId'], message['body']['action'], org_id))

    dev._server = SimpleNamespace(broadcast_server_event=broadcast_server_event, _connections={})

    for sub, args in (
        ('publish', {'version': 1, 'target': '@Development'}),
        ('disable', {'target': '@Development'}),
        ('remove', {'target': '@Development'}),
    ):
        assert (await handle_deploy_app(dev, _request(sub, **args)))['success'] is True

    assert broadcasts == [
        ('apaevt_deploy', 'acme.brandy', 'publish', 'org1'),
        ('apaevt_deploy', 'acme.brandy', 'disable', 'org1'),
        ('apaevt_deploy', 'acme.brandy', 'remove', 'org1'),
    ]
    assert invalidated == ['acme.brandy'] * 3


@pytest.mark.asyncio
async def test_publish_disable_remove_each_refresh_the_actors_manifest(registry, quiet_push):
    """Every binding change rebuilds the actor's manifest on all their sessions, not only a publish.

    A disabled or removed app must leave the shell's app list of the actor's other open sessions as a
    published one joins it.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready')
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')

    for sub, args in (
        ('publish', {'version': 1, 'target': '@Development'}),
        ('disable', {'target': '@Development'}),
        ('remove', {'target': '@Development'}),
    ):
        assert (await handle_deploy_app(dev, _request(sub, **args)))['success'] is True

    assert quiet_push == [
        {'user_id': 'u1', 'source': 'app-publish'},
        {'user_id': 'u1', 'source': 'app-disable'},
        {'user_id': 'u1', 'source': 'app-remove'},
    ]


# =============================================================================
# SERVING RESOLVERS — the /apps/<appId>/v<N>/ route's entitlement backing
# =============================================================================
# The `entry` verb is retired: nothing is minted. Clients construct the
# stable versioned URL from a version number, and the serve route asks
# these resolvers which versions the caller may fetch.


def _info(user_id='u1', org_id='org1', teams=None):
    """The AccountInfo stand-in the serve-route resolvers receive."""
    return SimpleNamespace(
        userId=user_id,
        organization={'id': org_id, 'teams': _TEAMS if teams is None else teams},
    )


# The dist/ dir the fake's v1 artifactPath maps to — the .json sibling's
# content dir (the layout both the build worker and the seeder write).
_V1_DIST = 'orgs/org1/files/.deployments/acme.brandy/v000001-fakesha1/dist'


@pytest.mark.asyncio
async def test_entitled_dirs_from_visible_publishes(registry):
    """An enabled caller-visible binding entitles its version's dist tree."""
    registry.add_version(1, '1.0.0')
    registry.seed_publish(AUD_TEAM, 1)

    assert await entitled_version_dirs(_info(), 'acme.brandy') == {1: _V1_DIST}
    # A caller outside the team AND outside the developer org has no road
    # to it (org2 has no rail for the app; the binding is team-scoped).
    assert await entitled_version_dirs(_info(user_id='u2', org_id='org2', teams=[]), 'acme.brandy') == {}


@pytest.mark.asyncio
async def test_entitled_public_counts_only_when_deployment_ready(registry):
    """A public binding on an un-approved deployment grants nothing; once the
    DEPLOYMENT is 'ready' it serves everyone — anonymous callers included.
    """
    registry.add_version(1, '1.0.0', publisher_id='someone-else', state='submit')
    registry.seed_publish(AUD_PUBLIC, 1)

    assert await entitled_version_dirs(None, 'acme.brandy') == {}

    registry.versions[0]['state'] = 'ready'
    assert await entitled_version_dirs(None, 'acme.brandy') == {1: _V1_DIST}


@pytest.mark.asyncio
async def test_entitled_developer_org_before_any_publish(registry):
    """The developer ORG's own built rail is entitled with no binding at all
    (the developer flow — the version picker lists the rail published or
    not). Org-scoped: every org member gets serving parity with the DEPLOY
    view's rail visibility; a caller from another org gets nothing.
    """
    registry.add_version(1, '1.0.0', publisher_id='u1')

    assert await entitled_version_dirs(_info(), 'acme.brandy') == {1: _V1_DIST}
    # Same org, different user — the rail is the ORG's, not the deployer's.
    assert await entitled_version_dirs(_info(user_id='u2', teams=[]), 'acme.brandy') == {1: _V1_DIST}
    # Another org entirely: no rail, no binding, no road.
    assert await entitled_version_dirs(_info(user_id='u3', org_id='org2', teams=[]), 'acme.brandy') == {}


def _gate_public(registry, required):
    """A ready public binding whose manifest declares ``required`` perms."""
    registry.add_version(1, '1.0.0', publisher_id='someone-else', state='ready')
    registry.seed_publish(AUD_PUBLIC, 1)
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']['requiredPermissions'] = required


def _outsider(perms):
    """An authenticated caller from ANOTHER org, so the developer rail never applies."""
    return SimpleNamespace(userId='u9', organization={'id': 'org2', 'teams': []}, sysPermissions=perms)


@pytest.mark.asyncio
async def test_entitled_requires_declared_permissions(registry):
    """rocketride-server#2401: an app declaring requiredPermissions must not
    serve its bundle to a caller the catalog hides it from. Anonymous and a
    permissionless caller get nothing; a holder of the permission does.
    """
    _gate_public(registry, ['sys.app'])

    assert await entitled_version_dirs(None, 'acme.brandy') == {}
    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {}
    assert await entitled_version_dirs(_outsider(['sys.app']), 'acme.brandy') == {1: _V1_DIST}


@pytest.mark.asyncio
async def test_entitled_permissions_all_required_and_admin_bypasses(registry):
    """ALL declared permissions are required, and sys.admin passes every
    gate, matching the catalog's _catalog_entries rule exactly.
    """
    _gate_public(registry, ['sys.app', 'sys.billing'])

    assert await entitled_version_dirs(_outsider(['sys.app']), 'acme.brandy') == {}
    assert await entitled_version_dirs(_outsider(['sys.app', 'sys.billing']), 'acme.brandy') == {1: _V1_DIST}
    assert await entitled_version_dirs(_outsider(['sys.admin']), 'acme.brandy') == {1: _V1_DIST}


@pytest.mark.asyncio
async def test_entitled_ungated_public_app_still_serves_anonymous(registry):
    """No requiredPermissions: the public app keeps serving pre-auth (the
    landing/home path must not regress).
    """
    _gate_public(registry, [])

    assert await entitled_version_dirs(None, 'acme.brandy') == {1: _V1_DIST}


# =============================================================================
# SUBSCRIPTION GATE — a subscription app's bytes go to subscribers only
# =============================================================================


def _store_app(registry, mode):
    """A ready public binding of org1's app whose listing mode is ``mode``."""
    _gate_public(registry, [])
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']['mode'] = mode


@pytest.fixture
def subscriptions(monkeypatch):
    """The account's subscription answers: {(org, app)} held, and every question asked."""
    held: set = set()
    asked: list = []

    async def has_subscription(org_id, registry_name):
        asked.append((org_id, registry_name))
        return (org_id, registry_name) in held

    monkeypatch.setattr(account_singleton, 'has_subscription', has_subscription, raising=False)
    return SimpleNamespace(held=held, asked=asked)


@pytest.mark.asyncio
async def test_a_subscription_app_is_served_only_to_a_subscriber(registry, subscriptions):
    """Another org's subscription app: no subscription, no bytes; an active or trialing one (the account's answer) serves."""
    _store_app(registry, 'subscription')

    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {}
    assert subscriptions.asked == [('org2', 'acme.brandy')]

    subscriptions.held.add(('org2', 'acme.brandy'))
    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {1: _V1_DIST}


@pytest.mark.asyncio
async def test_an_anonymous_caller_is_never_served_a_subscription_app(registry, subscriptions):
    """Anonymous is in nobody's org and holds no subscription."""
    _store_app(registry, 'subscription')

    assert await entitled_version_dirs(None, 'acme.brandy') == {}


@pytest.mark.asyncio
async def test_the_publishers_own_org_is_served_its_subscription_app_unasked(registry, subscriptions):
    """Nobody subscribes to their own app: the publisher org's members are served and no question is asked."""
    _store_app(registry, 'subscription')

    assert await entitled_version_dirs(_info(), 'acme.brandy') == {1: _V1_DIST}
    assert subscriptions.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['free', 'paywall'])
async def test_free_and_paywall_apps_are_served_without_a_subscription(registry, subscriptions, mode):
    """Only ``subscription`` is the server's to enforce: a paywall app opens for everyone and checks its features itself."""
    _store_app(registry, mode)

    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {1: _V1_DIST}
    assert await entitled_version_dirs(None, 'acme.brandy') == {1: _V1_DIST}
    assert subscriptions.asked == []


@pytest.mark.asyncio
async def test_the_grant_names_the_versions_a_subscriber_alone_is_served(registry, subscriptions):
    """The binding walk says which versions need the subscription and whose; it asks nothing itself."""
    from ai.account.app_deploy import entitled_serving

    _store_app(registry, 'subscription')

    grant = await entitled_serving(_outsider([]), 'acme.brandy')
    assert (grant.dirs, grant.subscription, grant.org_id) == ({1: _V1_DIST}, frozenset({1}), 'org2')
    own = await entitled_serving(_info(), 'acme.brandy')
    assert (own.dirs, own.subscription) == ({1: _V1_DIST}, frozenset())
    assert subscriptions.asked == []


@pytest.mark.asyncio
async def test_a_subscription_versions_icon_and_readme_are_named_for_everyone(registry, subscriptions):
    """The store shows a subscription app's icon and readme to the people deciding whether to subscribe: the grant names both files."""
    from ai.account.app_deploy import entitled_serving

    _store_app(registry, 'subscription')
    snapshot = registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']
    snapshot['iconPath'] = './icon.svg'
    snapshot['readmePath'] = '/apps/acme.brandy/docs/READ ME.md'

    grant = await entitled_serving(_outsider([]), 'acme.brandy')
    assert grant.previews == {1: frozenset({'icon.svg', 'docs/READ ME.md'})}
    anonymous = await entitled_serving(None, 'acme.brandy')
    assert anonymous.previews == {1: frozenset({'icon.svg', 'docs/READ ME.md'})}
    own = await entitled_serving(_info(), 'acme.brandy')
    assert own.previews is None, 'nothing is withheld from the publisher, so nothing needs a preview'

    snapshot['iconPath'] = '../escape.svg'
    snapshot['readmePath'] = ''
    assert (await entitled_serving(_outsider([]), 'acme.brandy')).previews is None


@pytest.mark.asyncio
async def test_a_failed_subscription_lookup_serves_nothing(registry, monkeypatch):
    """A lookup that fails is not a subscription: the bytes are withheld, never served on a guess."""
    _store_app(registry, 'subscription')

    async def has_subscription(org_id, registry_name):
        raise RuntimeError('database unavailable')

    monkeypatch.setattr(account_singleton, 'has_subscription', has_subscription, raising=False)
    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {}


@pytest.mark.asyncio
async def test_an_edition_without_store_billing_serves_a_subscription_app(registry):
    """The base account's ``has_subscription`` is True (OSS has no store billing): the gate changes nothing there."""
    from ai.account.base import AccountBase

    _store_app(registry, 'subscription')

    assert await AccountBase.has_subscription(account_singleton, 'org2', 'acme.brandy') is True
    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {1: _V1_DIST}


def test_one_rule_says_which_row_needs_a_subscription():
    """The inventory's ``unsubscribed`` and the serving gate read the same rule."""
    from ai.account.app_rows import needs_subscription

    row = {'orgId': 'org1', 'snapshot': {'mode': 'subscription'}}
    assert needs_subscription(row, 'org2') is True and needs_subscription(row, '') is True
    assert needs_subscription(row, 'org1') is False
    for mode in ('free', 'paywall', None):
        assert needs_subscription({'orgId': 'org1', 'snapshot': {'mode': mode}}, 'org2') is False
    assert needs_subscription({'orgId': 'org1'}, 'org2') is False


def test_a_platform_dev_tool_needs_a_subscription_whatever_its_mode():
    """One of the platform's own dev tools is served only with a subscription, except to its own publisher, unless it carries freeOnEveryPlan (exact case)."""
    from ai.account.app_rows import needs_subscription

    for mode in ('free', 'paywall', None):
        row = {'orgId': 'org1', 'snapshot': {'mode': mode, 'categories': ['tools', 'devTool']}}
        assert needs_subscription(row, 'org2', 'org1') is True and needs_subscription(row, '', 'org1') is True
        assert needs_subscription(row, 'org1', 'org1') is False
    plain = {'orgId': 'org1', 'snapshot': {'mode': 'free', 'categories': ['tools']}}
    assert needs_subscription(plain, 'org2', 'org1') is False
    open_tool = {'orgId': 'org1', 'snapshot': {'mode': 'free', 'categories': ['tools', 'devTool', 'freeOnEveryPlan']}}
    assert needs_subscription(open_tool, 'org2', 'org1') is False
    wrong_case = {'orgId': 'org1', 'snapshot': {'mode': 'free', 'categories': ['tools', 'devTool', 'freeoneveryplan']}}
    assert needs_subscription(wrong_case, 'org2', 'org1') is True


def test_another_publishers_dev_tool_follows_its_own_mode():
    """An app tagged devTool by a publisher that is not the platform needs no platform plan: its mode decides."""
    from ai.account.app_rows import needs_subscription

    for mode in ('free', 'paywall', None):
        row = {'orgId': 'org1', 'snapshot': {'mode': mode, 'categories': ['tools', 'devTool']}}
        # The platform org is another org, or the caller names none
        assert needs_subscription(row, 'org2', 'platform') is False
        assert needs_subscription(row, 'org2') is False and needs_subscription(row, 'org2', '') is False
    paid = {'orgId': 'org1', 'snapshot': {'mode': 'subscription', 'categories': ['devTool']}}
    assert needs_subscription(paid, 'org2', 'platform') is True


def test_the_dev_tool_category_is_matched_exactly():
    from ai.account.app_rows import is_dev_tool

    assert is_dev_tool(['devTool']) is True
    assert not any(is_dev_tool(value) for value in (None, 'devTool', ['devtool'], {'devTool': 1}))


@pytest.mark.asyncio
async def test_a_platform_dev_tool_is_served_only_to_an_org_whose_plan_includes_it(
    registry, subscriptions, monkeypatch
):
    """The platform's dev tool: the account is asked by the tool's name, and its answer decides; the publisher is not asked."""
    # The org that publishes the tool is the platform's
    monkeypatch.setattr(account_singleton, 'platform_org_id', lambda: 'org1', raising=False)
    _store_app(registry, 'free')
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']['categories'] = ['tools', 'devTool']

    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {}
    assert subscriptions.asked == [('org2', 'acme.brandy')]
    subscriptions.held.add(('org2', 'acme.brandy'))
    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {1: _V1_DIST}

    assert await entitled_version_dirs(_info(), 'acme.brandy') == {1: _V1_DIST}
    assert subscriptions.asked == [('org2', 'acme.brandy')] * 2


@pytest.mark.asyncio
async def test_another_publishers_dev_tool_is_served_with_no_plan(registry, subscriptions, monkeypatch):
    """A free app tagged devTool by a publisher that is not the platform opens for anyone: nobody is asked."""
    monkeypatch.setattr(account_singleton, 'platform_org_id', lambda: 'platform', raising=False)
    _store_app(registry, 'free')
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']['categories'] = ['tools', 'devTool']

    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {1: _V1_DIST}
    assert subscriptions.asked == []


@pytest.mark.asyncio
async def test_an_edition_without_store_billing_serves_a_dev_tool(registry, monkeypatch):
    """OSS answers every subscription question yes: the dev tools stay available there."""
    monkeypatch.setattr(account_singleton, 'platform_org_id', lambda: 'org1', raising=False)
    _store_app(registry, 'free')
    registry.publishes[('acme.brandy', registry._key(AUD_PUBLIC))]['snapshot']['categories'] = ['devTool']

    assert await entitled_version_dirs(_outsider([]), 'acme.brandy') == {1: _V1_DIST}


# =============================================================================
# BUILT GATE — a version serves/submits/publishes only once its build is ok
# =============================================================================


@pytest.mark.asyncio
async def test_entitled_excludes_unbuilt_and_failed_builds(registry):
    """An unbuilt version has an empty dist/ — never entitled, bound or not."""
    registry.add_version(1, '1.0.0', publisher_id='u1', build='building')
    registry.add_version(2, '1.0.1', publisher_id='u1', build='failed')
    registry.seed_publish(AUD_TEAM, 1)

    assert await entitled_version_dirs(_info(), 'acme.brandy') == {}


@pytest.mark.asyncio
async def test_open_dirs_serve_every_built_version(registry):
    """OSS serving is open: every BUILT version resolves, unbuilt never."""
    registry.add_version(1, '1.0.0')
    registry.add_version(2, '1.1.0', build='building')

    assert await open_version_dirs('acme.brandy') == {1: _V1_DIST}


# The store/ dir the fake's v1 artifactPath maps to for a PIPE (the bundle's files).
_V1_STORE = 'orgs/org1/files/.deployments/acme.brandy/v000001-fakesha1/store'


@pytest.mark.asyncio
async def test_open_dirs_serve_a_pipes_store_dir_unless_its_content_failed(registry):
    """A pipe never builds: every version serves its store/ dir except one whose content write failed."""
    registry.add_version(1, '1.0.0', kind='pipe', build=None)
    registry.add_version(2, '1.1.0', kind='pipe', build=None, state='failed')

    assert await open_version_dirs('acme.brandy', 'pipe') == {1: _V1_STORE}


@pytest.mark.asyncio
async def test_entitled_pipe_dirs_follow_the_pipe_gate(registry, monkeypatch):
    """A team binding entitles the pipe's store/ dir; a public binding needs a 'ready'
    deployment unconditionally (plan 10.1), ladder or not; the developer org's own rail
    serves without a binding.
    """
    registry.add_version(1, '1.0.0', kind='pipe', build=None, state='private')
    registry.seed_publish(AUD_TEAM, 1)

    assert await entitled_version_dirs(_info(), 'acme.brandy', 'pipe') == {1: _V1_STORE}
    assert await entitled_version_dirs(_info(user_id='u2', org_id='org2', teams=[]), 'acme.brandy', 'pipe') == {}

    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    registry.seed_publish(AUD_PUBLIC, 1)
    assert await entitled_version_dirs(None, 'acme.brandy', 'pipe') == {}
    registry.versions[0]['state'] = 'ready'
    assert await entitled_version_dirs(None, 'acme.brandy', 'pipe') == {1: _V1_STORE}


# =============================================================================
# ROWS OF ANOTHER KIND ARE NOT EVIDENCE (rocketride-ai/rocketride-saas#1011)
# =============================================================================
# On develop the pipe door accepted any project id, so another org could hold
# PIPE rows under a real app's id, with a forged metadata.build.status='ok'.
# Here no door can write such a row (a pipe's name is derived from its own
# developer id, plan S7, and the pipe door drops a sent build), but the serving
# readers still take only the rows of the kind they are asked for: a pipe row
# under an app's name, however it got there, serves nothing as an app.

_EVIL_PIPE_DIST = 'orgs/org-evil/files/.deployments/acme.brandy/v000007-fakesha7/dist'


def _install_forged_pipe_rows(registry, monkeypatch, org_id='org-evil'):
    """org1 keeps the real app rail; ``org_id`` gets one forged-built pipe row."""
    forged = {
        'version': 7,
        'sha256': 'sha-forged',
        'kind': 'pipe',
        'state': 'ready',
        'metadata': {'manifest': {'name': 'x'}, 'build': {'status': 'ok'}},
        'publishedAt': 9000,
        'publishedBy': {'userId': 'u-evil', 'display': 'M', 'email': 'm@evil.example'},
        'comment': '',
        'artifactPath': f'orgs/{org_id}/files/.deployments/acme.brandy/v000007-fakesha7.json',
    }

    async def deployments_versions(caller_org, project_id):
        if caller_org == org_id:
            return [forged]
        return list(registry.versions) if caller_org in ('org1', 'local') else []

    monkeypatch.setattr(account_singleton, 'deployments_versions', deployments_versions, raising=False)


@pytest.mark.asyncio
async def test_forged_pipe_rows_do_not_entitle_serving(registry, monkeypatch):
    """Another org's pipe row (its build marked 'ok') is not an app rail: it
    entitles nothing; the real app's public binding still serves.
    """
    registry.add_version(1, '1.0.0', publisher_id='dev1', state='ready')
    registry.seed_publish(AUD_PUBLIC, 1)
    _install_forged_pipe_rows(registry, monkeypatch)
    attacker = _info(user_id='u-evil', org_id='org-evil', teams=[])

    assert await entitled_version_dirs(attacker, 'acme.brandy') == {1: _V1_DIST}


@pytest.mark.asyncio
async def test_forged_pipe_rows_alone_entitle_nothing(registry, monkeypatch):
    """No public binding and no app rail of the caller's own: empty."""
    registry.add_version(1, '1.0.0', publisher_id='dev1', state='private')
    _install_forged_pipe_rows(registry, monkeypatch)

    assert await entitled_version_dirs(_info(user_id='u-evil', org_id='org-evil', teams=[]), 'acme.brandy') == {}


@pytest.mark.asyncio
async def test_the_real_developer_is_still_entitled_to_its_own_rail(registry):
    """The legitimate developer flow is unchanged: the org's own app rail serves."""
    registry.add_version(1, '1.0.0', publisher_id='u1')

    assert await entitled_version_dirs(_info(), 'acme.brandy') == {1: _V1_DIST}


@pytest.mark.asyncio
async def test_open_dirs_asked_for_an_app_ignore_pipe_rows(registry):
    """OSS open serving reads the kind it is asked for: a built-looking pipe row never serves as an app."""
    registry.add_version(1, '1.0.0', kind='pipe')

    assert await open_version_dirs('acme.brandy') == {}
    assert list(await open_version_dirs('acme.brandy', 'pipe')) == [1]


@pytest.mark.asyncio
async def test_submit_requires_green_build(registry):
    """Every review-queue entry must be a real, servable candidate — submit
    refuses a version whose own build has not completed. Deploying NEW
    versions is never gated; the gate is per-version and self-referential.
    """
    registry.add_version(1, '1.0.0', state='private', build='building')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('submit', version=1))
    assert result['success'] is False
    assert 'still building' in result['message']

    # The build goes green -> the same submit succeeds.
    registry.versions[0]['metadata']['build']['status'] = 'ok'
    result = await handle_deploy_app(conn, _request('submit', version=1))
    assert result['success'] is True
    assert result['body']['artifact']['state'] == 'submit'


@pytest.mark.asyncio
async def test_publish_refuses_unbuilt_version(registry, quiet_push):
    """A binding must never point at a version with no servable bytes."""
    registry.add_version(1, '1.0.0', state='private', build='queued')
    conn = _FakeConn(teams=_TEAMS)
    result = await handle_deploy_app(conn, _request('publish', version=1, target='@Development'))
    assert result['success'] is False
    assert 'still building' in result['message']
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_resolve_app_pins_skips_unbuilt_versions(registry):
    """The scope walk serves a pin only once its version's build is ok —
    an unbuilt pin is silently absent from the manifest until then.
    """
    registry.add_version(1, '1.0.0', state='ready', build='building')
    registry.seed_publish(AUD_PUBLIC, 1)

    from ai.account.app_deploy import resolve_app_pins as resolve

    assert await resolve('org1', 'u1', ['t1']) == []

    registry.versions[0]['metadata']['build']['status'] = 'ok'
    resolved = await resolve('org1', 'u1', ['t1'])
    assert [e['id'] for e in resolved] == ['acme.brandy']


# =============================================================================
# RESOLVE — the manifest scope walk (user > team > public; serving gate)
# =============================================================================


@pytest.mark.asyncio
async def test_resolve_app_pins_most_specific_audience_wins(registry):
    """On id collisions the user binding beats team, team beats public."""
    registry.add_version(1, '1.0.0', state='ready')
    registry.add_version(2, '1.1.0', state='private')
    registry.seed_publish(AUD_PUBLIC, 1)  # deployment 1 is 'ready' -> public serves
    registry.seed_publish(AUD_USER, 2)  # deployment 2 is 'private' -> internal serves

    resolved = await resolve_app_pins('org1', 'u1', ['t1'])

    assert len(resolved) == 1
    assert resolved[0]['id'] == 'acme.brandy'
    assert resolved[0]['version'] == '1.1.0'
    assert resolved[0]['public'] is False
    # The wire carries the version NUMBER, never a URL — clients construct
    # /apps/<appId>/v<N>/remoteEntry.js from registryVersion themselves.
    assert resolved[0]['registryVersion'] == 2
    assert 'entry' not in resolved[0]


@pytest.mark.asyncio
async def test_resolve_names_the_publisher_by_its_organizations_name_beside_its_developer_id(registry, monkeypatch):
    """The catalog and an app's detail show who published it by name; ``publisher`` keeps the developer id. An
    organization with no name on record, or a read that fails, leaves the name out and the entry listed.
    """
    registry.add_version(1, '1.0.0', state='ready')
    registry.seed_publish(AUD_PUBLIC, 1)
    asked = []

    async def org_names(org_ids):
        asked.append(sorted(org_ids))
        return {'org1': 'Acme Inc'}

    monkeypatch.setattr(account_singleton, 'org_names', org_names, raising=False)

    [entry] = await resolve_app_pins('org1', 'u1', [])

    assert (entry['publisher'], entry.get('publisherName')) == ('acme', 'Acme Inc')
    assert asked == [['org1']]

    async def unreadable(org_ids):
        raise RuntimeError('the organizations table is down')

    monkeypatch.setattr(account_singleton, 'org_names', unreadable, raising=False)
    [entry] = await resolve_app_pins('org1', 'u1', [])
    assert entry['publisher'] == 'acme' and 'publisherName' not in entry


@pytest.mark.asyncio
async def test_resolve_public_serves_only_ready_deployments(registry):
    """A public binding whose deployment is not 'ready' never reaches the store;
    a disabled binding never serves.
    """
    registry.add_version(1, '1.0.0', state='submit')
    registry.seed_publish(AUD_PUBLIC, 1)  # deployment still in review -> hidden

    resolved = await resolve_app_pins('org1', 'other-user', [])
    assert resolved == []

    # Approve the deployment -> the public store now serves it.
    registry.versions[0]['state'] = 'ready'
    resolved = await resolve_app_pins('org1', 'other-user', [])
    assert [r['id'] for r in resolved] == ['acme.brandy']
    assert resolved[0]['public'] is True


@pytest.mark.asyncio
async def test_resolve_public_without_ladder_serves_unapproved(registry, monkeypatch):
    """Without the review ladder (OSS) a public binding serves like an
    internal rung: any non-'failed' deployment reaches the desktop.
    """
    monkeypatch.setattr(account_singleton, 'review_ladder', False, raising=False)
    registry.add_version(1, '1.0.0', state='private')
    registry.seed_publish(AUD_PUBLIC, 1)

    resolved = await resolve_app_pins('org1', 'other-user', [])
    assert [r['id'] for r in resolved] == ['acme.brandy']

    # 'failed' still never serves — the built gate outranks the open rung.
    registry.versions[0]['state'] = 'failed'
    assert await resolve_app_pins('org1', 'other-user', []) == []


@pytest.mark.asyncio
async def test_resolve_rewrites_icon_and_readme_to_versioned_urls(registry):
    """The manifest's app-relative icon ('./icon.svg') and readme resolve to
    the version's immutable serving URLs — the build harvest copies both
    into the version's dist/ tree, so the shell's <img> and readme pane
    load them (the readme was a raw path the shell rendered as text). A
    seeded manifest names the file by its served path under the id
    ('/apps/<id>/icon.svg', the seeder copies that tree into dist/): the
    version slots in behind the id. Undeclared ones are omitted.
    """
    registry.add_version(1, '1.0.0', state='ready')
    registry.seed_publish(AUD_PUBLIC, 1)
    row = registry.publishes[('acme.brandy', 'public~')]

    row['snapshot'] = {'name': 'Brandy', 'iconPath': './icon.svg', 'readmePath': 'docs/README.md'}
    resolved = await resolve_app_pins('org1', 'u1', [])
    assert resolved[0]['icon'] == '/apps/acme.brandy/v1/icon.svg'
    assert resolved[0]['readme'] == '/apps/acme.brandy/v1/docs/README.md'

    row['snapshot'] = {
        'name': 'Brandy',
        'iconPath': '/apps/acme.brandy/icon.svg',
        'readmePath': '/apps/acme.brandy/README.md',
    }
    resolved = await resolve_app_pins('org1', 'u1', [])
    assert resolved[0]['icon'] == '/apps/acme.brandy/v1/icon.svg'
    assert resolved[0]['readme'] == '/apps/acme.brandy/v1/README.md'

    row['snapshot'] = {'name': 'Brandy'}
    resolved = await resolve_app_pins('org1', 'u1', [])
    assert 'icon' not in resolved[0] and 'readme' not in resolved[0]


@pytest.mark.parametrize(
    'kind, path, url',
    [
        ('app', './icon.svg', '/apps/acme.brandy/v3/icon.svg'),
        ('app', 'docs\\README.md', '/apps/acme.brandy/v3/docs/README.md'),
        ('app', '/apps/acme.brandy/icon.svg', '/apps/acme.brandy/v3/icon.svg'),
        ('pipe', 'images/flow.png', '/pipelines/acme.brandy/v3/images/flow.png'),
        ('pipe', '/pipelines/acme.brandy/icon.svg', '/pipelines/acme.brandy/v3/icon.svg'),
        ('pipe', 'icons/logo#dark v2.svg', '/pipelines/acme.brandy/v3/icons/logo%23dark%20v2.svg'),
        ('app', '', None),
        ('app', None, None),
        ('app', '../other/icon.svg', None),
        ('app', '/apps/other.app/icon.svg', None),
        ('pipe', '/apps/acme.brandy/icon.svg', None),
    ],
)
def test_artifact_file_url_is_the_one_builder_for_both_kinds(kind, path, url):
    """One prefix-aware builder: the kind's prefix, the id, the version, the relative path; None when unsafe."""
    assert artifact_file_url(kind, 'acme.brandy', 3, path) == url


@pytest.mark.asyncio
async def test_resolve_internal_serves_unapproved_but_not_failed(registry):
    """Internal (team/user) bindings serve any internal-eligible deployment
    ('private'/'submit'/'ready') but never a 'failed' one.
    """
    registry.add_version(1, '1.0.0', state='submit')
    registry.seed_publish(AUD_TEAM, 1)

    resolved = await resolve_app_pins('org1', 'u1', ['t1'])
    assert [r['id'] for r in resolved] == ['acme.brandy']

    registry.versions[0]['state'] = 'failed'
    resolved = await resolve_app_pins('org1', 'u1', ['t1'])
    assert resolved == []


# =============================================================================
# PUBLISHER: the store's DEVELOPER field is never empty (#2977), and it is the
# app id's developer namespace, never a name the manifest declares
# =============================================================================


def _public_listing(registry, manifest, snapshot):
    """Bind version 1 publicly with the given stored manifest and binding snapshot.

    ``manifest=None`` models a version with no stored appManifest (a legacy
    binary deploy): the artifact then carries no metadata. Otherwise the
    artifact gets the registry entry's metadata attached, as both real
    backends do for app artifacts.
    """
    registry.add_version(1, '1.0.0', state='ready', manifest=manifest)
    if manifest is None:
        registry.versions[0]['metadata'].pop('manifest')
    else:
        registry.artifacts[1]['metadata'] = registry.versions[0]['metadata']
    registry.seed_publish(AUD_PUBLIC, 1)
    registry.publishes[('acme.brandy', 'public~')]['snapshot'] = snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'manifest, snapshot',
    [
        # A version bound before the snapshot kept a publisher.
        ({'name': 'Brandy', 'publisher': 'mithilesh_app'}, {'name': 'Brandy'}),
        # A manifest and a snapshot that both declare a name.
        ({'name': 'Brandy', 'publisher': 'Acme Labs'}, {'name': 'Brandy', 'publisher': 'an older copy'}),
        # No stored manifest, a snapshot that declares one.
        (None, {'name': 'Brandy', 'publisher': 'Acme Labs'}),
        # Nothing declared anywhere.
        ({'name': 'Brandy'}, {'name': 'Brandy'}),
        ({'name': 'Brandy', 'publisher': '   '}, {'name': 'Brandy', 'publisher': ''}),
        (None, {'name': 'Brandy'}),
        # The scaffold's no-developer-id placeholder, left behind after the
        # id was renamed into the org's namespace for deploy.
        ({'name': 'Brandy', 'publisher': 'local'}, {'name': 'Brandy', 'publisher': 'local'}),
    ],
)
async def test_resolve_publisher_is_the_developer_namespace(registry, manifest, snapshot):
    """Every listing names the publishing org's developer id: the app id's
    namespace segment, which deploy and publish guarantee is that org's
    registered developer id. A declared ``publisher`` (free text, or the
    reserved ``local`` placeholder) is never listed, so no manifest can claim
    another publisher and no entry is left without one.
    """
    _public_listing(registry, manifest, snapshot)

    resolved = await resolve_app_pins('org1', 'other-user', [])

    assert resolved[0]['publisher'] == 'acme'


@pytest.mark.parametrize(
    'app_id, expected',
    [
        # A seeded platform app.
        ('rocketride.aparavi', 'rocketride'),
        # An app id may be the bare developer id itself.
        ('acme', 'acme'),
        ('acme.brandy', 'acme'),
        ('acme.tools.viewer', 'acme'),
    ],
)
def test_namespace_of_never_returns_empty(app_id, expected):
    """The publisher is the id's first segment, for every id deploy accepts."""
    assert namespace_of(app_id) == expected


def test_developer_id_required_names_the_ways_in():
    """One refusal for every door that needs a developer id (#3077)."""
    message = developer_id_required('Running a deployment')
    assert message.startswith('Running a deployment requires a registered developer id')
    assert 'Rocket Builder or the VS Code extension' in message
    assert 'npm CLI' in message
    assert 'rocketride app developer register <id>' in message
    assert 'registerDeveloper(id)' in message
    assert 'register_developer(id)' in message
    assert 'rrext_' not in message


def test_rail_entry_carries_the_registry_deletable_flag():
    """The app rail passes the registry read's ``deletable`` through (plan 2.3): the
    card draws its delete mark from this flag alone; a row without one is not
    deletable (an older row source, never a guess).
    """
    entry = {'version': 4, 'state': 'private', 'sha256': 'ab', 'publishedAt': 1.0, 'comment': '', 'deletable': True}
    assert _rail_entry(entry, {'appVersion': '0.1.0'})['deletable'] is True
    assert _rail_entry({**entry, 'deletable': False}, None)['deletable'] is False
    assert _rail_entry({k: v for k, v in entry.items() if k != 'deletable'}, None)['deletable'] is False


# =============================================================================
# PUBLIC-PAGES GATE: publicPages/site validated on the public rung only
# =============================================================================


def _platform_request(subcommand, **args):
    """An rrext_deploy_app request for the platform's home app."""
    return {'command': 'rrext_deploy_app', 'arguments': {'subcommand': subcommand, 'appId': 'rocketride.home', **args}}


@pytest.fixture
def no_published_pages(monkeypatch):
    """No other platform app holds page claims (the gate's collision feed),
    and the version's build output carries no app-manifest.json: the
    manifest under test is metadata.manifest.

    A platform app's publish schedules a page-map rebuild: it is a no-op
    here, and the rebuild state is restored after the test, so nothing
    reaches the real account or store.
    """
    import ai.modules.shell.public_pages as pp
    from ai.account.store import StorageNotFoundError

    async def load_published(acct=None, strict=False, exclude=''):
        return []

    async def no_files(path):
        raise StorageNotFoundError(path)

    async def no_rebuild(acct=None):
        return True

    monkeypatch.setattr(pp, 'load_published', load_published)
    monkeypatch.setattr(pp, 'read_artifact_file', no_files)
    monkeypatch.setattr(pp, 'artifact_file_info', no_files)
    monkeypatch.setattr(pp, 'page_map', pp.PageMap())
    monkeypatch.setattr(pp.page_map, 'rebuild', no_rebuild)


@pytest.mark.asyncio
async def test_public_publish_accepts_valid_public_pages(registry, quiet_push, no_published_pages, monkeypatch):
    monkeypatch.setenv('RR_PUBLIC_ROOT_APPS', 'rocketride.home')
    manifest = {'name': 'Home', 'publicPages': [{'path': '/', 'title': 'Home'}, {'path': '/pricing', 'title': 'P'}]}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest=manifest)
    dev = _FakeConn(teams=_TEAMS, developer_id='rocketride')
    result = await handle_deploy_app(dev, _platform_request('publish', version=1, target='@public'))
    assert result['success'] is True
    assert len(registry.set_calls) == 1


@pytest.mark.asyncio
async def test_public_publish_rejects_invalid_public_pages(registry, quiet_push, no_published_pages, monkeypatch):
    monkeypatch.setenv('RR_PUBLIC_ROOT_APPS', 'rocketride.home')
    manifest = {'name': 'Home', 'publicPages': [{'path': '/Pricing', 'title': 'P'}, {'path': '/api/x', 'title': 'A'}]}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest=manifest)
    dev = _FakeConn(teams=_TEAMS, developer_id='rocketride')
    result = await handle_deploy_app(dev, _platform_request('publish', version=1, target='@public'))
    assert result['success'] is False
    assert 'Version 1 of rocketride.home cannot go public: ' in result['message']
    assert 'must be lowercase' in result['message'] and "reserved prefix '/api'" in result['message']
    assert registry.set_calls == []  # no binding was created


@pytest.mark.asyncio
async def test_internal_rungs_skip_the_public_pages_gate(registry, quiet_push, no_published_pages):
    # The aggregate reads the public rung only: a team pin of a work-in-progress
    # manifest (pre-release) is the developer's business.
    manifest = {'name': 'Home', 'publicPages': [{'path': '/Bad', 'title': 'P'}]}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest=manifest)
    dev = _FakeConn(teams=_TEAMS, developer_id='rocketride')
    result = await handle_deploy_app(dev, _platform_request('publish', version=1, target='@Development'))
    assert result['success'] is True


@pytest.mark.asyncio
async def test_third_party_public_pages_rejected_at_publish(registry, quiet_push, no_published_pages):
    manifest = {'name': 'Brandy', 'publicPages': [{'path': '/brandy', 'title': 'B'}]}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest=manifest)
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')
    result = await handle_deploy_app(dev, _request('publish', version=1, target='@public'))
    assert result['success'] is False and 'platform capability' in result['message']
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_third_party_site_alone_publishes(registry, quiet_push, no_published_pages):
    # A store app's generic 'site' key can never take effect, so it never blocks a publish.
    manifest = {'name': 'Brandy', 'site': {'title': 'Brandy', 'docsUrl': 'not a url'}}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest=manifest)
    dev = _FakeConn(teams=_TEAMS, developer_id='acme')
    result = await handle_deploy_app(dev, _request('publish', version=1, target='@public'))
    assert result['success'] is True
    assert len(registry.set_calls) == 1


@pytest.mark.asyncio
async def test_public_pages_gate_fails_closed_on_storage_errors(registry, quiet_push, no_published_pages, monkeypatch):
    import ai.modules.shell.public_pages as pp

    async def broken(acct=None, strict=False, exclude=''):
        raise RuntimeError('store down')

    monkeypatch.setattr(pp, 'load_published', broken)
    monkeypatch.setenv('RR_PUBLIC_ROOT_APPS', 'rocketride.home')
    manifest = {'name': 'Home', 'publicPages': [{'path': '/', 'title': 'Home'}]}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest=manifest)
    dev = _FakeConn(teams=_TEAMS, developer_id='rocketride')
    result = await handle_deploy_app(dev, _platform_request('publish', version=1, target='@public'))
    assert result['success'] is False
    assert result['message'] == 'Could not verify the publicPages claims of rocketride.home: store down'
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_public_pages_gate_fails_closed_without_an_artifact_path(registry, quiet_push, no_published_pages):
    # An empty artifactPath would map the version to the store's root dist/.
    registry.add_version(1, '1.0.0', publisher_id='u1', state='ready', manifest={'name': 'Home'})
    registry.versions[-1]['artifactPath'] = ''
    dev = _FakeConn(teams=_TEAMS, developer_id='rocketride')
    result = await handle_deploy_app(dev, _platform_request('publish', version=1, target='@public'))
    assert result['success'] is False and 'no artifact path' in result['message']
    assert registry.set_calls == []


# =============================================================================
# ONE SESSION PER VERB
# =============================================================================


def _another_person():
    """Another person's session in another org: what a second auth on the connection installs."""
    return SimpleNamespace(
        userId='u2',
        displayName='User Two',
        email='u2@example.com',
        organization={'id': 'org2', 'teams': [], 'developerId': 'other'},
    )


def _refreshed(conn, **changes):
    """The same person's session again (a token refresh), with ``changes`` to what it carries."""
    fields = dict(vars(conn._account_info))
    fields['organization'] = {**fields['organization'], **changes}
    return SimpleNamespace(**fields)


def _then_session(monkeypatch, name, conn, info):
    """Once the registry call ``name`` answers, ``info`` holds the connection, as a second auth leaves it."""
    original = getattr(account_singleton, name)

    async def answered_then_replaced(*args, **kwargs):
        result = await original(*args, **kwargs)
        conn._account_info = info
        return result

    monkeypatch.setattr(account_singleton, name, answered_then_replaced, raising=False)


@pytest.mark.asyncio
async def test_a_publish_binds_nothing_once_another_person_holds_the_connection(registry, quiet_push, monkeypatch):
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    # The first await (the app's home org) answers, and another person signs in on the connection
    _then_session(monkeypatch, 'deployments_versions', conn, _another_person())

    result = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert result == {'success': False, 'message': _APP_SESSION_CHANGED}
    assert registry.set_calls == []
    assert quiet_push == []


@pytest.mark.asyncio
async def test_a_publish_made_before_the_session_changed_names_its_own_session_and_answers_no_one(
    registry, quiet_push, monkeypatch
):
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    _then_session(monkeypatch, 'publish_set', conn, _another_person())

    result = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    # The binding stands, for the person who asked, and their manifest is refreshed, never the next person's
    assert registry.set_calls[0]['audience'] == {'type': 'user', 'id': 'u1', 'name': 'User One'}
    assert quiet_push == [{'user_id': 'u1', 'source': 'app-publish'}]
    # The next person gets no row: a refusal saying the change was made
    assert result == {'success': False, 'message': _APP_DONE_SESSION_CHANGED}


@pytest.mark.asyncio
async def test_a_refresh_of_the_same_persons_session_with_the_same_rights_still_publishes(
    registry, quiet_push, monkeypatch
):
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    _then_session(monkeypatch, 'deployments_versions', conn, _refreshed(conn))

    result = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert result['success'] is True
    assert len(registry.set_calls) == 1


@pytest.mark.asyncio
async def test_a_refresh_that_takes_a_team_away_is_a_change(registry, quiet_push, monkeypatch):
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    _then_session(monkeypatch, 'deployments_versions', conn, _refreshed(conn, teams=[]))

    result = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert result == {'success': False, 'message': _APP_SESSION_CHANGED}
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_a_read_goes_only_to_the_session_that_asked(registry, monkeypatch):
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    _then_session(monkeypatch, 'deployments_versions', conn, _another_person())

    result = await handle_deploy_app(conn, _request('versions'))

    assert result == {'success': False, 'message': _APP_READ_SESSION_CHANGED}


@pytest.mark.asyncio
async def test_an_error_naming_the_apps_versions_goes_only_to_the_session_that_asked(registry, quiet_push, monkeypatch):
    registry.add_version(1, '1.0.0', publisher_id='u1')
    conn = _FakeConn(teams=_TEAMS)
    _then_session(monkeypatch, 'deployments_versions', conn, _another_person())

    # Version 9 does not exist: the asker would hear so, the next person hears only that the session changed
    result = await handle_deploy_app(conn, _request('publish', version=9, target='@team'))

    assert result == {'success': False, 'message': _APP_SESSION_CHANGED}


@pytest.mark.asyncio
async def test_a_deploy_writes_every_row_as_the_deploying_session_and_answers_no_one_after_it(
    registry, content_store, monkeypatch
):
    from ai.modules.task.types import SessionChanged

    registry.add_version(1, '1.0.0', state='submit')
    actors = []
    set_state = account_singleton.set_artifact_state

    async def recorded(org_id, project_id, version, new_state, actor):
        actors.append((org_id, version, actor['userId']))
        return await set_state(org_id, project_id, version, new_state, actor)

    monkeypatch.setattr(account_singleton, 'set_artifact_state', recorded, raising=False)
    conn = _FakeConn()
    # The version is allocated, and another person signs in before its content, review and build
    _then_session(monkeypatch, 'deployments_publish', conn, _another_person())

    with pytest.raises(SessionChanged) as refused:
        await handle_app_add(conn, _add_request(data=_app_zip()))

    assert str(refused.value) == _APP_DONE_SESSION_CHANGED
    # The version and the withdrawn review are the deploying person's, in their org
    assert registry.publish_calls[0]['actor']['userId'] == 'u1'
    assert actors == [('org1', 1, 'u1')]
    states = {int(v['version']): str(v['state']) for v in registry.versions}
    assert states == {1: 'private', 2: 'private'}


# =============================================================================
# WHAT A VERSION USES
# =============================================================================

#: A model node whose service declares an Anthropic connection scoped by its model.
_LLM = 'rocketride.llm_test'


@pytest.fixture
def connected(monkeypatch):
    """_LLM takes a connection; every other node takes none."""
    from ai.modules.task import task_credentials
    from ai.modules.task.task_credentials import CredentialDecl, ScopeField

    decl = CredentialDecl('anthropic', (ScopeField('model'),))
    monkeypatch.setattr(task_credentials, 'service_credential', lambda provider: decl if provider == _LLM else None)


def _connected_pipe(project_id, connection='Anthropic'):
    """A webhook -> _LLM pipe in the file's wrapper form; ``connection`` '' names none."""
    config = {'model': 'claude-haiku-4-5', **({'connection': connection} if connection else {})}
    hook = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
    llm = {'id': 'llm_1', 'provider': _LLM, 'config': config, 'input': [{'lane': 'questions', 'from': 'webhook_1'}]}
    pipeline = {'schema': 2, 'project_id': project_id, 'source': 'webhook_1', 'components': [hook, llm]}
    return json.dumps({'pipeline': pipeline})


@pytest.mark.asyncio
async def test_add_records_what_each_pipe_uses_and_a_client_sent_record_never_stands(
    registry, content_store, connected
):
    """metadata.uses is the server's: every pipe of the bundle, each entry naming its file; the reply carries it."""
    forged = [{'node': 'evil', 'type': 'anthropic', 'name': 'Theirs'}]
    data = _app_zip(
        files={'pipelines/a.pipe': _connected_pipe('a'), 'shared/b.pipe': _connected_pipe('b', connection='Other')}
    )
    result = await handle_app_add(_FakeConn(), _add_request(data=data, metadata={'projectId': 'wc-1', 'uses': forged}))

    assert result['success'] is True
    uses = registry.publish_calls[0]['metadata']['uses']
    assert [(use['pipe'], use['node'], use['type'], use['name']) for use in uses] == [
        ('pipelines/a.pipe', 'llm_1', 'anthropic', 'Anthropic'),
        ('shared/b.pipe', 'llm_1', 'anthropic', 'Other'),
    ]
    assert uses[0]['settings'] == {'model': 'claude-haiku-4-5'} and uses[0]['platformNode'] is True
    assert result['body']['artifact']['uses'] == uses


@pytest.mark.asyncio
async def test_add_refuses_a_pipe_whose_node_names_no_connection_naming_the_file_and_the_node(
    registry, content_store, connected
):
    """Its first run would refuse the node: the deploy refuses the version, naming the file and the node."""
    data = _app_zip(files={'pipelines/a.pipe': _connected_pipe('a'), 'pipelines/b.pipe': _connected_pipe('b', '')})
    result = await handle_app_add(_FakeConn(), _add_request(data=data))

    assert result['success'] is False
    assert result['message'].startswith('pipelines/b.pipe: Node "llm_1" takes a')
    assert registry.publish_calls == [] and _written(content_store) == {}


@pytest.fixture
def rail_connected(monkeypatch):
    """_LLM is a node the rail alone serves: its declaration is known only once the request resolved it."""
    from ai.modules.task import node_store, task_credentials
    from ai.modules.task.task_credentials import CredentialDecl, ScopeField

    decl = CredentialDecl('anthropic', (ScopeField('model'),))

    async def resolve(account_info, pipeline, *, strict=True):
        named = {component.get('provider') for component in pipeline.get('components') or []}
        return {_LLM: {'definition': {}, 'entry': {}, 'schema': {}}} if _LLM in named else {}

    monkeypatch.setattr(node_store, 'resolve', resolve)
    monkeypatch.setattr(
        task_credentials,
        'service_credential',
        lambda provider: decl if provider == _LLM and _LLM in node_store._resolved.get() else None,
    )


@pytest.mark.asyncio
async def test_add_reads_a_rail_nodes_connection_before_it_checks_and_records_the_pipes(
    registry, content_store, rail_connected
):
    """A node the rail serves is resolved for the bundle's pipes: one naming no connection is refused, one is recorded."""
    unnamed = _app_zip(files={'pipelines/a.pipe': _connected_pipe('a', '')})
    named = _app_zip(files={'pipelines/a.pipe': _connected_pipe('a')})

    refused = await handle_app_add(_FakeConn(), _add_request(data=unnamed))
    added = await handle_app_add(_FakeConn(), _add_request(data=named))

    recorded = [(use['node'], use['name']) for use in registry.publish_calls[0]['metadata']['uses']]
    assert (refused['success'], len(registry.publish_calls), recorded) == (False, 1, [('llm_1', 'Anthropic')])
    assert added['success'] is True


def test_a_rail_row_carries_the_versions_record_and_none_when_it_has_none():
    use = {'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'pipe': 'pipelines/a.pipe'}

    assert _rail_entry({'version': 1, 'metadata': {'uses': [use]}}, {})['uses'] == [use]
    assert 'uses' not in _rail_entry({'version': 1, 'metadata': {}}, {})


class _Ring:
    """A keyring whose only connection is the caller's own Anthropic."""

    def named(self, *, org_id, levels, provider, name):
        from ai.credentials.keyring import AccountRef

        if ('user', 'u1') in levels and provider == 'anthropic':
            return AccountRef('row-1', 'user', 'anthropic', name, '', {}, {}, status='active')
        return None


@pytest.fixture
def keyring():
    """The registered keyring; removed after."""
    from ai.credentials.keyring import set_keyring_backend

    set_keyring_backend(_Ring())
    yield
    set_keyring_backend(None)


@pytest.mark.asyncio
async def test_publishing_answers_what_the_version_uses_and_what_its_audience_lacks(registry, quiet_push, keyring):
    """A team is offered the team's and the workspace's connections: the publisher's own does not reach it."""
    use = {'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'pipe': 'pipelines/a.pipe'}
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    registry.versions[0]['metadata']['uses'] = [use]
    conn = _FakeConn(teams=_TEAMS)

    to_team = await handle_deploy_app(conn, _request('publish', version=1, target='@Development'))
    to_me = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert (to_team['body']['uses'], to_team['body']['unavailable']) == ([use], [{**use, 'reason': 'name_not_found'}])
    assert (to_me['body']['uses'], to_me['body']['unavailable']) == ([use], [])


@pytest.mark.asyncio
async def test_a_catalog_entry_carries_what_its_version_uses_and_nothing_where_none_was_recorded(registry):
    """The Catalog and the app's detail read the winning version's record; one recorded before it says nothing."""
    use = {'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'pipe': 'pipelines/a.pipe'}
    registry.add_version(1, '1.0.0', state='private')
    registry.seed_publish({'type': 'org', 'id': 'org1'}, 1)
    (before,) = await resolve_app_pins('org1', 'u1', [])

    registry.versions[0]['metadata']['uses'] = [use]
    (after,) = await resolve_app_pins('org1', 'u1', [])

    assert 'uses' not in before and after['uses'] == [use]


@pytest.mark.asyncio
async def test_publishing_a_version_that_records_nothing_answers_neither(registry, quiet_push, keyring):
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')

    result = await handle_deploy_app(_FakeConn(teams=_TEAMS), _request('publish', version=1, target='@Development'))

    assert result['success'] is True
    assert 'uses' not in result['body'] and 'unavailable' not in result['body']


# =============================================================================
# THE CHECK BEFORE PUBLISHING (rrext_deploy_app uses)
# =============================================================================

#: One recorded use of an app version: the Anthropic connection named "Anthropic", in one of its pipes.
_USE = {'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'pipe': 'pipelines/a.pipe'}


def _admin_conn():
    """The caller, an admin of the organization, in the Development team."""
    conn = _FakeConn(teams=_TEAMS)
    conn._account_info.organization['permissions'] = ['org.admin']
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('target', 'lacking'),
    [
        # A team and the workspace read their own levels: the publisher's own connection reaches neither
        ('@Development', [{**_USE, 'reason': 'name_not_found'}]),
        ('@org', [{**_USE, 'reason': 'name_not_found'}]),
        # A personal space reads the publisher's own levels
        ('@me', []),
    ],
)
async def test_the_check_answers_what_the_publish_to_that_audience_answers(
    registry, quiet_push, keyring, target, lacking
):
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    registry.versions[0]['metadata']['uses'] = [_USE]
    conn = _admin_conn()

    check = await handle_deploy_app(conn, _request('uses', version=1, target=target))
    published = await handle_deploy_app(conn, _request('publish', version=1, target=target))

    assert check == {'success': True, 'body': {'uses': [_USE], 'unavailable': lacking}}
    assert check['body'] == {key: published['body'][key] for key in ('uses', 'unavailable')}


@pytest.mark.asyncio
async def test_the_check_stores_nothing(registry, quiet_push, keyring):
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    registry.versions[0]['metadata']['uses'] = [_USE]
    versions = [dict(entry) for entry in registry.versions]

    check = await handle_deploy_app(_FakeConn(teams=_TEAMS), _request('uses', version=1, target='@Development'))

    assert check == {'success': True, 'body': {'uses': [_USE], 'unavailable': [{**_USE, 'reason': 'name_not_found'}]}}
    assert (registry.set_calls, registry.publishes, registry.history, quiet_push) == ([], {}, [], [])
    assert registry.versions == versions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('teams', 'target'),
    [
        # A member of the team without the right to publish an app to it
        ([{'id': 't1', 'name': 'Development', 'permissions': []}], '@Development'),
        # Not the workspace's admin
        (_TEAMS, '@org'),
    ],
)
async def test_a_person_who_may_not_publish_there_is_refused_as_the_publish_refuses_them(
    registry, quiet_push, keyring, teams, target
):
    registry.add_version(1, '1.0.0', publisher_id='u1', state='private')
    registry.versions[0]['metadata']['uses'] = [_USE]
    conn = _FakeConn(teams=teams)

    check = await handle_deploy_app(conn, _request('uses', version=1, target=target))
    published = await handle_deploy_app(conn, _request('publish', version=1, target=target))

    assert check == published and check['success'] is False
    assert registry.set_calls == []


@pytest.mark.asyncio
async def test_a_version_the_person_may_not_reach_is_refused_as_the_publish_refuses_it(registry, quiet_push, keyring):
    # Another developer's version, published to none of the caller's audiences: no personal pin of it
    registry.add_version(1, '1.0.0', publisher_id='dev1', state='private')
    conn = _FakeConn(teams=_TEAMS)

    check = await handle_deploy_app(conn, _request('uses', version=1, target='@me'))
    published = await handle_deploy_app(conn, _request('publish', version=1, target='@me'))

    assert check == published and check['success'] is False
    assert registry.set_calls == []
