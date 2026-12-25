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
The shipped deployment files: the Helm chart and the development compose stack.

Read as files, never rendered (no helm or docker is needed): the chart's values
are YAML, its templates are checked for the lines that carry each property, and
the compose files are YAML.

- The engine's health address is ``/version``: the server starts without the
  standard endpoints, so ``/ping`` is never registered and answers 401.
- Under the chart's read-only root filesystem every folder the engine writes at
  run time is a mounted volume, and the account file store has one of its own
  that ``RR_STORE_URL`` names by default.
- Every port the compose stack publishes is bound to loopback unless the
  operator names another address for that service.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / 'deploy' / 'helm' / 'rocketride'
TEMPLATES = CHART / 'templates'
DOCKER = ROOT / 'docker'
DOCS = ROOT / 'docs' / 'public' / 'product' / 'operate' / 'self-hosting'

#: The engine's public health address: registered whatever the server's standard endpoints
HEALTH_PATH = '/version'

#: How a template reads the probe address: the readiness probe's HTTP path, or the public health address
#: when that probe is an exec or tcpSocket handler and has no httpGet block
PROBE_PATH_LOOKUP = f'dig "httpGet" "path" "{HEALTH_PATH}" .Values.engine.readinessProbe'

#: The folders the engine writes at run time in the image, besides the store, each of which must be a mount
#: under a read-only root: /tmp (the run-log spool, task homes, app-build scratch), /opt/data (every task's
#: paths.base), the engine cache (install.lock and the install verdicts), the run folders, the nodes a run
#: unpacks, and HOME (the saved connections in .rocketlib, uv, pip and the model caches)
RUNTIME_WRITE_PATHS = (
    '/tmp',
    '/opt/data',
    '/opt/rocketride/cache',
    '/opt/rocketride/nodes',
    '/opt/rocketride/envs',
    '/home/rocketride',
)

#: A published port bound to an address the operator may name per service, loopback by default
_BOUND_PORT = re.compile(r'^\$\{([A-Z][A-Z0-9_]*_BIND):-127\.0\.0\.1\}:')


def _load(path: Path) -> Any:
    """Parse one YAML file."""
    return yaml.safe_load(path.read_text(encoding='utf-8'))


def _values() -> Dict[str, Any]:
    """The chart's default values."""
    return _load(CHART / 'values.yaml')


def _compose_ports() -> Iterator[Tuple[str, str, str]]:
    """Every published port of both compose files, as (file name, service, entry)."""
    for name in ('docker-compose.yml', 'docker-compose.override.yml'):
        services = (_load(DOCKER / name) or {}).get('services') or {}
        for service, spec in services.items():
            for entry in (spec or {}).get('ports') or []:
                yield name, service, str(entry)


def _mount_paths(template: str) -> List[str]:
    """The literal and templated mountPath values of a template, as written."""
    return [match.strip() for match in re.findall(r'mountPath:\s*(.+)', template)]


# =============================================================================
# The health address
# =============================================================================


@pytest.mark.parametrize('probe', ['readinessProbe', 'livenessProbe', 'startupProbe'])
def test_chart_probes_use_the_public_version_endpoint(probe):
    """Every default probe asks /version, the address the server answers without a key."""
    assert _values()['engine'][probe]['httpGet']['path'] == HEALTH_PATH


def test_helm_test_pod_asks_the_probe_address():
    """The helm test pod asks the address the probes ask, read from the values, not a path of its own."""
    template = (TEMPLATES / 'tests' / 'test-connection.yaml').read_text(encoding='utf-8')
    assert '/ping' not in template
    assert PROBE_PATH_LOOKUP in template


def test_chart_notes_name_no_ping():
    """The install notes send the operator to the probe address."""
    notes = (TEMPLATES / 'NOTES.txt').read_text(encoding='utf-8')
    assert '/ping' not in notes
    assert PROBE_PATH_LOOKUP in notes


@pytest.mark.parametrize('path', [CHART / 'README.md', DOCS / 'kubernetes.md'], ids=['chart README', 'kubernetes.md'])
def test_chart_docs_name_ping_only_as_the_wrong_address(path):
    """A page names /ping only to say it answers 401; no probe, override or check is pointed at it."""
    text = path.read_text(encoding='utf-8')
    for paragraph in text.split('\n\n'):
        if '/ping' in paragraph:
            assert '401' in paragraph, paragraph


def test_compose_engine_healthcheck_uses_version():
    """The compose engine's healthcheck asks /version, as the image's own does."""
    check = ' '.join(_load(DOCKER / 'docker-compose.yml')['services']['engine']['healthcheck']['test'])
    assert f'localhost:5565{HEALTH_PATH}' in check
    assert '/ping' not in check


# =============================================================================
# Writable paths under the read-only root
# =============================================================================


def test_chart_keeps_the_root_filesystem_read_only():
    """What the engine writes goes on volumes, never on a writable root."""
    assert _values()['engine']['securityContext']['readOnlyRootFilesystem'] is True


@pytest.mark.parametrize('path', RUNTIME_WRITE_PATHS)
def test_every_runtime_write_path_is_a_mount(path):
    """Each folder the engine writes at run time is mounted into the engine container."""
    template = (TEMPLATES / 'deployment.yaml').read_text(encoding='utf-8')
    assert path in _mount_paths(template)


def test_store_has_a_volume_and_rr_store_url_names_it():
    """The default store is a volume of its own, and the default RR_STORE_URL is that volume's mount."""
    deployment = (TEMPLATES / 'deployment.yaml').read_text(encoding='utf-8')
    configmap = (TEMPLATES / 'configmap.yaml').read_text(encoding='utf-8')

    # The engine is told to use it when engine.env names no store, and the engine container mounts it
    assert re.search(r'RR_STORE_URL:.*filesystem://.*\.Values\.engine\.store\.mountPath', configmap)
    assert '.Values.engine.store.mountPath' in ' '.join(_mount_paths(deployment))

    # A mount of its own, at a path outside every other volume
    store = _values()['engine'].get('store') or {}
    assert str(store.get('mountPath', '')).startswith('/')
    assert not any(store['mountPath'].startswith(path + '/') for path in RUNTIME_WRITE_PATHS)

    # emptyDir unless a claim is asked for, in the chart's PVC values
    persistence = store.get('persistence') or {}
    assert persistence.get('enabled') is False
    assert {'existingClaim', 'storageClass', 'accessModes', 'size'} <= set(persistence)


def _volume_at(section: str, mount_path: str) -> str:
    """The volume a section of a template mounts at ``mount_path``, or '' when it mounts none there.

    Args:
        section: The template text of one container (its ``volumeMounts`` entries as written).
        mount_path: The path the volume is mounted at.

    Returns:
        The volume's name.
    """
    # Each entry is a `- name:` line followed by its `mountPath:` line
    mounts = dict((path, name) for name, path in re.findall(r'-\s*name:\s*(\S+)\s*\n\s*mountPath:\s*(\S+)', section))
    return mounts.get(mount_path, '')


def test_engine_cache_is_seeded_from_the_image():
    """The engine cache volume starts with the image's cache: the shipped base constraints are not compiled again."""
    deployment = (TEMPLATES / 'deployment.yaml').read_text(encoding='utf-8')

    # The init container copies the image's cache into whatever it mounts at /cache
    init = deployment.split('initContainers:', 1)[1].split('containers:', 1)[0]
    engine = deployment.split('initContainers:', 1)[1].split('containers:', 1)[1].split('volumes:', 1)[0]
    assert '/opt/rocketride/cache/' in init

    # That volume is the one the engine reads as its cache, so the copy is what the engine starts with
    seeded = _volume_at(init, '/cache')
    assert seeded, 'the init container mounts no volume at /cache, the target of its copy'
    assert _volume_at(engine, '/opt/rocketride/cache') == seeded


# =============================================================================
# The chart's default image
# =============================================================================


def test_chart_app_version_is_the_server_version_the_release_tags_the_image_with():
    """
    The chart's default engine tag is its appVersion, and that is the version a release publishes the image under.

    The release reads the server version from the root package.json (``_init.yaml``) and pushes
    ``rocketride-engine:<that version>`` (``_docker.yaml``); the chart is installed from the checkout, so a version
    bump that leaves appVersion behind deploys an older engine than the chart beside it.
    """
    # The release's own link: the server version is package.json's, and the engine image is tagged with it
    init = (ROOT / '.github' / 'workflows' / '_init.yaml').read_text(encoding='utf-8')
    docker = (ROOT / '.github' / 'workflows' / '_docker.yaml').read_text(encoding='utf-8')
    assert "jq -r '.version' package.json" in init
    assert 'rocketride-engine:${{ inputs.server_version }}' in docker

    # The chart's default tag is its appVersion, and appVersion is that same version
    assert re.search(
        r'default\s+\.Chart\.AppVersion\s+\.Values\.engine\.image\.tag',
        (TEMPLATES / '_helpers.tpl').read_text(encoding='utf-8'),
    )
    assert _values()['engine']['image']['tag'] == ''
    server_version = json.loads((ROOT / 'package.json').read_text(encoding='utf-8'))['version']
    assert str(_load(CHART / 'Chart.yaml')['appVersion']) == server_version


# =============================================================================
# The state the self-hosting docs tell an operator to keep
# =============================================================================

#: The engine's state outside a task, as the code places it: the saved connections and their key in the home
#: folder's .rocketlib (``task_server._register_default_keyring``), and the default account file store in its
#: store folder (``Store._get_default_storage_url``): the keyring through ``store.home_rocketlib_folder`` (the
#: home folder alone), the store through ``store.rocketlib_folder``
_KEYRING_SOURCE = ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'modules' / 'task' / 'task_server.py'
_STORE_SOURCE = ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'account' / 'store.py'


def test_the_engine_keeps_its_state_where_the_docs_say():
    """The paths the docs list are the code's: a change to either side must change the docs too."""
    keyring = _KEYRING_SOURCE.read_text(encoding='utf-8')
    assert 'home = home_rocketlib_folder()' in keyring
    assert 'folder = str(home)' in keyring
    assert "path = os.path.join(folder, 'credentials.json')" in keyring
    store = _STORE_SOURCE.read_text(encoding='utf-8')
    assert "Path.home() / '.rocketlib'" in store
    assert "rocketlib_folder() / 'store'" in store


@pytest.mark.parametrize(
    ('page', 'paths'),
    [
        (
            'index.md',
            ['~/.rocketlib/credentials.json', 'credentials.key', '~/.rocketlib/store', '`data/` beside the runtime'],
        ),
        (
            'docker.md',
            [
                '/home/rocketride/.rocketlib/credentials.json',
                '/home/rocketride/.rocketlib/credentials.key',
                '/home/rocketride/.rocketlib/store',
                '`/opt/data`',
                '-v rocketride-home:/home/rocketride',
            ],
        ),
        (
            'kubernetes.md',
            ['/home/rocketride/.rocketlib/credentials.json', '`/opt/data`', 'engine.store.persistence.enabled'],
        ),
    ],
)
def test_each_self_hosting_page_names_every_place_the_engine_keeps_state(page, paths):
    """Each install type's page lists the saved connections, the store and the task data, the paths to keep."""
    text = (DOCS / page).read_text(encoding='utf-8')
    missing = [path for path in paths if path not in text]
    assert missing == []


# =============================================================================
# The compose commands the docs give
# =============================================================================


def test_every_build_context_service_is_active_without_a_profile():
    """
    A service the engine builds from (``additional_contexts: service:<name>``) is in every command's model.

    Compose leaves a service in a profile out of every command run without that profile, and then refuses the whole
    file ("declares unknown service ... as additional contexts"): ``docker compose up``, ``ps``, ``logs`` and
    ``config`` would all fail as documented. A build-only service is kept in the model and never run (scale 0).
    """
    services = _load(DOCKER / 'docker-compose.yml')['services']
    for name, spec in services.items():
        contexts = ((spec or {}).get('build') or {}).get('additional_contexts') or {}
        for context in contexts.values():
            if not str(context).startswith('service:'):
                continue
            base = services[str(context)[len('service:') :]]
            assert not base.get('profiles'), f'{name} builds from {context}, which only exists under a profile'
            assert base.get('scale') == 0, f'{context} is a build-only service, so it must never run a container'


# =============================================================================
# Compose port binds
# =============================================================================


def test_every_compose_port_is_bound_to_loopback_by_default():
    """No compose port is published on every interface unless the operator names the address."""
    ports = list(_compose_ports())
    assert ports
    unbound = [(name, service, entry) for name, service, entry in ports if not _BOUND_PORT.match(entry)]
    assert unbound == []


def test_every_bind_variable_is_documented():
    """Each service's bind variable is listed in .env.example and in the docker README."""
    names = {_BOUND_PORT.match(entry).group(1) for _, _, entry in _compose_ports() if _BOUND_PORT.match(entry)}
    example = (DOCKER / '.env.example').read_text(encoding='utf-8')
    readme = (DOCKER / 'README.md').read_text(encoding='utf-8')
    for name in sorted(names):
        assert re.search(rf'^#?\s*{name}=127\.0\.0\.1$', example, re.MULTILINE), name
        assert name in readme, name


def test_helm_does_not_configure_unread_database_env_vars():
    """No Helm values, examples, or Kubernetes docs wire Postgres/Chroma via unread env vars."""
    helm_dir = ROOT / 'deploy' / 'helm'
    examples_dir = helm_dir / 'examples'
    assert not (examples_dir / 'external-postgres.yaml').exists()
    assert not (examples_dir / 'external-chroma.yaml').exists()
    unread = re.compile(r'\b(POSTGRES_(HOST|PORT|USER|DB|PASSWORD)|CHROMA_(HOST|PORT|AUTH_TOKEN))\b')
    for path in (
        list(helm_dir.rglob('*.yaml'))
        + list(helm_dir.rglob('*.md'))
        + [
            DOCS / 'kubernetes.md',
            CHART / 'templates' / 'NOTES.txt',
        ]
    ):
        text = path.read_text(encoding='utf-8')
        assert not unread.search(text), f'{path.relative_to(ROOT)} configures unread database env vars'


def test_helm_store_url_example_parses_once_uncommented():
    """Uncommenting the RR_STORE_URL example under engine.env, as the README asks before scaling out, gives valid YAML."""
    text = (CHART / 'values.yaml').read_text(encoding='utf-8')
    example = "    # RR_STORE_URL: 's3://my-bucket/rocketride'\n"
    assert text.count(example) == 1
    values = yaml.safe_load(text.replace(example, "    RR_STORE_URL: 's3://my-bucket/rocketride'\n"))
    assert values['engine']['env'] == {'RR_STORE_URL': 's3://my-bucket/rocketride'}


def test_helm_does_not_ship_unread_log_level_or_worker_threads():
    """Helm chart files and Kubernetes docs do not advertise unread LOG_LEVEL/WORKER_THREADS."""
    assert not _values()['engine']['env']
    assert 'data: {}' in (TEMPLATES / 'configmap.yaml').read_text(encoding='utf-8')
    helm_dir = ROOT / 'deploy' / 'helm'
    dead = re.compile(r'\b(LOG_LEVEL|WORKER_THREADS)\b|log level,\s*worker threads', re.IGNORECASE)
    for path in (
        list(helm_dir.rglob('*.yaml'))
        + list(helm_dir.rglob('*.md'))
        + [
            DOCS / 'kubernetes.md',
            CHART / 'templates' / 'NOTES.txt',
        ]
    ):
        text = path.read_text(encoding='utf-8')
        assert not dead.search(text), f'{path.relative_to(ROOT)} references unread LOG_LEVEL/WORKER_THREADS'
