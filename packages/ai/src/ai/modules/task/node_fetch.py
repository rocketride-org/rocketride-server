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
A run's nodes, handed to it over its data channel (``node.manifests``, ``node.fetch``).

An engine starts with no node. A run works out which nodes its pipeline
needs and asks the server for their manifests (``node.manifests``): for each
node, the version the rail serves the run's owner, with the digest of its
files. The run compares that digest with the copy in its own nodes folder
and, for each node it lacks at that version, asks for the package
(``node.fetch``). It unpacks them and only then loads its nodes and its
pipeline (``ai/node.py``).

Both commands are start-up commands: the server answers them between the
run's two channel signals and never once the pipeline is running.

The server decides what a run is served. Each node is resolved on the rail
for the run's owner, through that owner's rungs (``@me``, a team, ``@org``,
``@public``), when the server prepares the run (``node_store.resolve_kinds``):
a seeded node by ``node_deploy.resolve_platform_nodes``, a published node by
``node_deploy.resolve_nodes``. A request names nodes by the name the pipeline uses
and nothing else: never an owner, a version or a path. A node the run asks
for that its owner is not served is not handed over.
"""

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from rocketlib import debug

from .task_channel import PHASE_STARTUP, ChannelRefused, ChannelReply, register_channel_command

if TYPE_CHECKING:
    from .task_engine import TaskEngine

#: The command that returns the manifests of the nodes a run names
COMMAND_MANIFESTS = 'node.manifests'

#: The command that hands over one node's package
COMMAND_FETCH = 'node.fetch'

#: The most nodes one request may name: far above any pipeline, and a bound on a reply's size
MAX_NODES_PER_REQUEST = 1000


def _served(task: 'TaskEngine') -> Dict[str, Dict[str, Any]]:
    """
    The nodes the rail serves this run's owner, by the name its pipeline uses.

    Args:
        task: The run, taken from the connection.

    Returns:
        provider -> the resolved version (``module``, ``sha256``, ``manifest``, ``version``, ``orgId``,
        ``artifactPath``): the seeded nodes its pipeline names, then the published ones.
    """
    return {**(getattr(task, 'platform_nodes', None) or {}), **(getattr(task, 'nodes', None) or {})}


def _manifest_of(provider: str, node: Dict[str, Any]) -> Dict[str, Any]:
    """
    What a run is told about one node it is served.

    Args:
        provider: The name the pipeline uses for the node.
        node: The resolved version.

    Returns:
        ``{provider, id, module, sha256, version}``: the node's id on the rail, the folder it unpacks into
        under the run's nodes folder, the digest of that version's files and the version number.
    """
    return {
        'provider': provider,
        'id': str(node.get('nodeId') or provider),
        'module': str(node['module']),
        'sha256': str(node['sha256']),
        'version': int(node.get('version') or 0),
    }


async def _node_manifests(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    The manifests of the nodes a run names, as the rail serves them to its owner.

    Args:
        task: The run, taken from the connection.
        arguments: ``{nodes: [name, ...]}``: the nodes the run's pipeline needs, by the name the pipeline
            uses (a seeded node's type, a published node's ``<developerId>.<name>``).
        data: Unused.

    Returns:
        ``{nodes: [manifest, ...], notServed: [name, ...]}``. ``nodes`` holds one manifest
        (``_manifest_of``) per named node the owner is served. ``notServed`` lists the names no rung serves
        the owner: a node the run has on disk already (the shared core, a node of its node sources), or one
        that does not exist or is not published to the owner, which the engine refuses by name when it
        loads the pipeline.

    Raises:
        ChannelRefused: ``nodes`` is not a list of names, or names too many.
    """
    named = (arguments or {}).get('nodes')
    if not isinstance(named, list) or not all(isinstance(name, str) for name in named):
        raise ChannelRefused('the request must name its nodes as a list of names')
    if len(named) > MAX_NODES_PER_REQUEST:
        raise ChannelRefused(f'the request names more than {MAX_NODES_PER_REQUEST} nodes')

    served = _served(task)
    manifests: List[Dict[str, Any]] = []
    not_served: List[str] = []
    for name in sorted({name.lower() for name in named if name}):
        node = served.get(name)
        if node is None:
            not_served.append(name)
        else:
            manifests.append(_manifest_of(name, node))
    return ChannelReply(body={'nodes': manifests, 'notServed': not_served})


async def _node_fetch(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    The package of one node the run's owner is served.

    Args:
        task: The run, taken from the connection.
        arguments: ``{provider}``: the name the pipeline uses for the node.
        data: Unused.

    Returns:
        ``{provider, module, sha256, version, size}`` and the package's bytes: the version the rail serves
        the owner, the one ``node.manifests`` named.

    Raises:
        ChannelRefused: The owner is not served that node, or its package cannot be read.
    """
    from ai.account.node_deploy import read_package

    provider = str((arguments or {}).get('provider') or '').lower()
    node = _served(task).get(provider)
    if node is None:
        # Only what the rail serves this run's owner: a run cannot ask for another node, version or path
        raise ChannelRefused(f'{provider or "(no node named)"} is not served to this run')
    try:
        package = await read_package(node)
    except Exception as e:  # noqa: BLE001 - the store's failure is the refusal's reason
        debug(f'Task {getattr(task, "id", "?")}: {COMMAND_FETCH} could not read the package of {provider}: {e!r}')
        raise ChannelRefused(f'the package of {provider} could not be read') from e
    debug(
        f'Task {getattr(task, "id", "?")}: {COMMAND_FETCH} served {provider} v{node.get("version")} '
        f'({len(package)} bytes)'
    )
    return ChannelReply(
        body={
            'provider': provider,
            'module': str(node['module']),
            'sha256': str(node['sha256']),
            'version': int(node.get('version') or 0),
            'size': len(package),
        },
        data=package,
    )


register_channel_command(COMMAND_MANIFESTS, _node_manifests, PHASE_STARTUP)
register_channel_command(COMMAND_FETCH, _node_fetch, PHASE_STARTUP)
