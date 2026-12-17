# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.
# =============================================================================

"""
A pipeline built in code, from the workspace's own catalog (plan package 6b).

A ``.pipe`` is written many ways — the canvas, by hand, ``rocketride pipe
new``, an agent generating one, ``client.use(pipeline=...)``, an app. This is
the code-side way, and it is DERIVED: every component, setting, lane and slot
it accepts is one the workspace's vendored catalog declares
(``.rocketride/services-catalog.json`` and
``.rocketride/schema/<provider>.json``, written by ``rocketride login`` /
``init``). Nothing about any node is written into this file, so it cannot
drift from the nodes the server actually runs — which is the whole reason to
derive it rather than hand-write ``define_agent(model=, prompt=, tools=)``
signatures that freeze one topology and one setting list in source.

It asserts nothing about what an agent IS: the topology is the caller's, and
the output is a plain dict for ``client.use(pipeline=...)`` or a ``.pipe``
file. ``rocketride validate`` remains the check — this refuses what the
catalog does not declare, and the server still judges the rest.

    from rocketride import PipelineBuilder

    build = PipelineBuilder('brief', name='Research brief')
    source = build.add('agent_source')
    agent = build.add('agent_rocketride', max_waves=8).reads('questions', source)
    build.add('llm_anthropic', model='claude-opus-5-5').serves('llm', agent)
    build.add('memory_internal').serves('memory', agent)
    build.add('response_answers').reads('answers', agent)
    build.start_at(source)
    pipeline = build.build()

Every refusal names what the catalog does say, so a wrong name is one line
away from the right one.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

# ==== Constants ===============================================================

#: Where a workspace's vendored catalog lives, relative to its root.
CATALOG_DIR = '.rocketride'
CATALOG_FILE = 'services-catalog.json'
SCHEMA_DIR = 'schema'

#: The pipeline format this builder writes (``ROCKETRIDE_PIPELINES.md``).
PIPELINE_SCHEMA = 2
PIPELINE_VERSION = 1

#: The lanes map key a SOURCE produces on.
SOURCE_LANES = '_source'

#: What a re-provision fixes, said wherever this file's catalog is too old.
REPROVISION = "run 'rocketride login' (or 'rocketride init') to vendor this server's catalog again"

#: A parameter's public name: the server's own rule (``PUBLIC_NAME`` in
#: ``ai/common/parameters.py``), ASCII only, so a name this accepts the server
#: accepts too. ``str.isalnum`` would also pass ``café``, which it refuses.
PUBLIC_NAME = re.compile(r'[A-Za-z0-9_]+')


class BuilderError(ValueError):
    """A pipeline the workspace's catalog does not allow.

    Raised with a sentence that names what the catalog does declare, so the
    caller can correct the name without reading the catalog themselves.
    """


def _not_added(component: 'Component') -> BuilderError:
    """
    The refusal for a component another builder made.

    Its id would name a component this pipeline does not contain, so a
    reference to it is refused rather than written.

    Args:
        component: The foreign component.

    Returns:
        The error to raise.
    """
    return BuilderError(f"component '{component.id}' was not added to this pipeline: add it with this builder's add()")


def _leaves(properties: Any) -> Dict[str, str]:
    """
    The leaves of one level of a schema: each one's final name -> its path.

    Args:
        properties: The level's ``properties`` list.

    Returns:
        The leaves; a later leaf of the same final name replaces an earlier one.
    """
    out: Dict[str, str] = {}
    for leaf in properties if isinstance(properties, list) else []:
        if not isinstance(leaf, Mapping):
            continue
        path = str(leaf.get('path') or leaf.get('name') or '')
        if path:
            out[path.rsplit('.', 1)[-1]] = path
    return out


def _blocks(properties: Any) -> Dict[str, Dict[str, Any]]:
    """
    The branch blocks the selectors of one level of a schema declare.

    A selector is a leaf whose ``enum`` gives each value its own
    ``properties``. A ``.pipe`` stores the leaves of each branch in a block
    named by the branch, beside the selector (llm_openai's
    ``model: 'custom'`` reads its model id from ``custom: {customModel}``).
    A block takes what a level takes: its leaves, and the blocks of any
    selector inside it.

    Args:
        properties: The level's ``properties`` list.

    Returns:
        Branch name -> ``{'selector': its selector's path, 'settings': the
        branch's leaves, 'blocks': the branch's own blocks}``.
    """
    out: Dict[str, Dict[str, Any]] = {}
    for leaf in properties if isinstance(properties, list) else []:
        enum = leaf.get('enum') if isinstance(leaf, Mapping) else None
        if not isinstance(enum, Mapping):
            continue
        selector = str(leaf.get('path') or leaf.get('name') or '')
        for branch, body in enum.items():
            if isinstance(body, Mapping) and isinstance(body.get('properties'), list):
                out[str(branch)] = {
                    'selector': selector,
                    'settings': _leaves(body['properties']),
                    'blocks': _blocks(body['properties']),
                }
    return out


def _checked(provider: str, prefix: str, name: str, value: Any, leaves: Dict[str, str], blocks: Dict[str, Any]) -> Any:
    """
    One setting as it is stored, once the level it is set at declares it.

    Args:
        provider: The component name, for the refusal.
        prefix: The blocks the setting sits in (``custom.``), for the refusal.
        name: The setting's name at its level.
        value: Its value; for a branch block, a mapping of the block's settings.
        leaves: The level's leaves.
        blocks: The level's branch blocks.

    Returns:
        The value, a block's as a plain dict of its checked settings.

    Raises:
        BuilderError: A name the level does not declare, or a block given
            something other than a mapping.
    """
    if name in leaves:
        return value
    block = blocks.get(name)
    if block is None:
        offers = ', '.join(sorted(leaves)[:12]) or 'none'
        if blocks:
            offers += f'; or the blocks: {", ".join(sorted(blocks)[:12])}'
        raise BuilderError(f"'{provider}' declares no setting '{prefix}{name}'; it takes: {offers}")
    if not isinstance(value, Mapping):
        raise BuilderError(
            f"'{provider}' setting '{prefix}{name}' is a block of settings (the '{name}' branch of "
            f"'{block['selector']}'), not a single value"
        )
    return {
        key: _checked(provider, f'{prefix}{name}.', key, inner, block['settings'], block['blocks'])
        for key, inner in value.items()
    }


# ==== The catalog =============================================================


class Catalog:
    """
    The workspace's vendored catalog: what components exist and what they take.

    Read once per builder and never written. Two files per workspace: the
    index (one entry per component) and one schema per component, which is
    the server's own definition verbatim.
    """

    def __init__(self, workspace: str = '.') -> None:
        """
        Read the catalog of ``workspace``.

        Args:
            workspace: The workspace root (the directory holding
                ``.rocketride/``).

        Raises:
            BuilderError: The workspace has no vendored catalog.
        """
        self.root = os.path.join(workspace, CATALOG_DIR)
        index_path = os.path.join(self.root, CATALOG_FILE)
        if not os.path.isfile(index_path):
            raise BuilderError(f'{index_path} does not exist: {REPROVISION}')
        with open(index_path, encoding='utf-8') as handle:
            entries = json.load(handle)
        self.entries: Dict[str, Dict[str, Any]] = {
            str(entry.get('name')): entry for entry in entries if isinstance(entry, Mapping) and entry.get('name')
        }
        self._schemas: Dict[str, Optional[Dict[str, Any]]] = {}

    # ---- the index ------------------------------------------------------------

    def entry(self, provider: str) -> Dict[str, Any]:
        """
        One component's index entry.

        Args:
            provider: The component name as the catalog lists it.

        Returns:
            The entry.

        Raises:
            BuilderError: The catalog lists no such component.
        """
        found = self.entries.get(provider)
        if found is None:
            near = ', '.join(self.nearest(provider)) or 'nothing like it'
            raise BuilderError(f"this workspace's catalog has no component '{provider}'; did you mean: {near}")
        return found

    def nearest(self, provider: str, limit: int = 5) -> List[str]:
        """
        The listed names most like ``provider``, for a refusal to name.

        Args:
            provider: The name that was not found.
            limit: How many to name.

        Returns:
            The names, best first.
        """
        import difflib

        return (
            difflib.get_close_matches(provider, sorted(self.entries), n=limit, cutoff=0.4)
            or sorted(name for name in self.entries if provider and provider.lower() in name.lower())[:limit]
        )

    def schema(self, provider: str) -> Dict[str, Any]:
        """
        One component's full definition, as the server served it.

        Args:
            provider: The component name.

        Returns:
            The definition; ``{}`` when the workspace carries no file for it.
        """
        if provider not in self._schemas:
            # The catalog sync writes each schema under a percent-encoded
            # name (custom%node -> custom%25node.json), so it is read under
            # the same one, from the sync's own encoder. Imported here, as
            # deploy.py imports from it, to keep rocketride_common out of the
            # SDK's import-time graph
            from rocketride_common.provision import _sanitize_service_name

            path = os.path.join(self.root, SCHEMA_DIR, f'{_sanitize_service_name(provider)}.json')
            try:
                with open(path, encoding='utf-8') as handle:
                    self._schemas[provider] = json.load(handle)
            except (OSError, ValueError):
                self._schemas[provider] = None
        return self._schemas[provider] or {}

    # ---- what a component takes and produces ---------------------------------

    def settings(self, provider: str) -> Optional[Dict[str, str]]:
        """
        The settings a component takes: its final name -> its schema path.

        Every config key is stored under the LAST dot-separated component of
        its path (``google.defaultTo`` is stored as ``defaultTo``), which is
        what a ``.pipe`` carries and therefore what this builder writes.

        Args:
            provider: The component name.

        Returns:
            The settings, or None when the vendored schema carries no
            property list at all (an older provision): the caller is told to
            re-provision rather than silently allowed anything.
        """
        properties = self.schema(provider).get('properties')
        if not isinstance(properties, list):
            return None
        return _leaves(properties)

    def blocks(self, provider: str) -> Dict[str, Dict[str, Any]]:
        """
        The branch blocks a component's selectors declare, beside its settings.

        A selector such as llm_openai's ``model`` stores each branch's leaves
        in a block named by the branch (``custom: {customModel: ...}``), which
        a ``.pipe`` keeps nested and so does this builder.

        Args:
            provider: The component name.

        Returns:
            Branch name -> ``{'selector', 'settings', 'blocks'}``: the
            selector's path, the branch's leaves by final name, and the
            blocks of any selector inside the branch. Empty when the schema
            declares no selector.
        """
        return _blocks(self.schema(provider).get('properties'))

    def params(self, provider: str) -> Optional[List[str]]:
        """
        The leaves a caller may set PER CALL, by their schema path.

        Args:
            provider: The component name.

        Returns:
            The paths, or None when the vendored schema carries no parameter
            list (an older provision).
        """
        params = self.schema(provider).get('params')
        if not isinstance(params, list):
            return None
        return [str(one.get('field')) for one in params if isinstance(one, Mapping) and one.get('field')]

    def produces(self, provider: str) -> List[str]:
        """
        The output lanes a component produces, in declaration order.

        A source produces on ``_source``; every other component produces the
        output lanes of the input lanes it reads.

        Args:
            provider: The component name.

        Returns:
            The lane names, without repeats.
        """
        lanes = self.entry(provider).get('lanes')
        out: List[str] = []
        if isinstance(lanes, Mapping):
            for produced in lanes.values():
                for lane in produced if isinstance(produced, (list, tuple)) else []:
                    if lane not in out:
                        out.append(str(lane))
        return out

    def slots(self, provider: str) -> List[str]:
        """
        The control slots a component offers (its ``invoke`` channels).

        Args:
            provider: The component name.

        Returns:
            The slot names.
        """
        invoke = self.entry(provider).get('invoke')
        return sorted(invoke) if isinstance(invoke, Mapping) else []


# ==== A component =============================================================


class Component:
    """
    One component of a pipeline being built.

    Returned by :meth:`PipelineBuilder.add`; every method returns the
    component, so a node and its wiring read as one statement.
    """

    def __init__(self, builder: 'PipelineBuilder', component_id: str, provider: str) -> None:
        """
        Hold the component's identity (the builder creates these).

        Args:
            builder: The builder it belongs to.
            component_id: Its id in the pipeline.
            provider: Its catalog name.
        """
        self._builder = builder
        self.id = component_id
        self.provider = provider
        self.config: Dict[str, Any] = {}
        self.input: List[Dict[str, str]] = []
        self.control: List[Dict[str, str]] = []

    def __repr__(self) -> str:
        """The component as a reader of a traceback sees it."""
        return f'<Component {self.id} ({self.provider})>'

    def set(self, **settings: Any) -> 'Component':
        """
        Set configuration the catalog declares for this component.

        Args:
            **settings: Setting name -> value, by the name a ``.pipe``
                stores (the last component of the schema path). A selector's
                branch block is a mapping of that branch's settings, stored
                nested as a ``.pipe`` stores it
                (``model='custom', custom={'customModel': 'my-model'}``).

        Returns:
            This component.

        Raises:
            BuilderError: A setting this component does not declare, or a
                workspace whose vendored schema carries no settings at all.
                Nothing is set when any one setting is refused.
        """
        catalog = self._builder.catalog
        declared = catalog.settings(self.provider)
        if declared is None:
            raise BuilderError(
                f"this workspace's schema for '{self.provider}' carries no settings, so none can be "
                f'checked: {REPROVISION}'
            )
        blocks = catalog.blocks(self.provider)
        checked = {name: _checked(self.provider, '', name, value, declared, blocks) for name, value in settings.items()}
        self.config.update(checked)
        return self

    def reads(self, lane: str, producer: 'Component') -> 'Component':
        """
        Read one lane of another component (an ``input`` link).

        Args:
            lane: The lane to read.
            producer: The component that produces it.

        Returns:
            This component.

        Raises:
            BuilderError: The producer declares no such output lane, or
                another builder made it.
        """
        if producer._builder is not self._builder:
            raise _not_added(producer)
        produced = self._builder.catalog.produces(producer.provider)
        # A producer declaring `*` (a forward node) produces any lane, as the
        # engine's own lane check takes it
        if lane not in produced and '*' not in produced:
            offers = ', '.join(produced) or 'no output lanes'
            raise BuilderError(f"'{producer.provider}' does not produce '{lane}'; it produces: {offers}")
        self.input.append({'lane': lane, 'from': producer.id})
        return self

    def serves(self, slot: str, controller: 'Component') -> 'Component':
        """
        Serve one of another component's control slots (a ``control`` link).

        The CONTROLLED component declares the link, as a ``.pipe`` does: an
        LLM serves an agent's ``llm`` slot, the node that delivers a run's
        result serves an Agent source's ``onComplete`` slot. A delivery node
        declares the slot among its classes and implements the call of that
        name; the engine's validation refuses a link to one that does not.

        Args:
            slot: The slot's classType (``llm``, ``memory``, ``tool``,
                ``onComplete``...).
            controller: The component whose slot this fills.

        Returns:
            This component.

        Raises:
            BuilderError: The controller offers no such slot, or another
                builder made it.
        """
        if controller._builder is not self._builder:
            raise _not_added(controller)
        offered = self._builder.catalog.slots(controller.provider)
        if slot not in offered:
            names = ', '.join(offered) or 'no control slots'
            raise BuilderError(f"'{controller.provider}' offers no slot '{slot}'; it offers: {names}")
        self.control.append({'classType': slot, 'from': controller.id})
        return self

    def as_dict(self) -> Dict[str, Any]:
        """
        The component as a ``.pipe`` carries it.

        Returns:
            The component dict, with the links it has and no empty ones.
        """
        out: Dict[str, Any] = {'id': self.id, 'provider': self.provider, 'config': dict(self.config)}
        if self.input:
            out['input'] = [dict(link) for link in self.input]
        if self.control:
            out['control'] = [dict(link) for link in self.control]
        return out


# ==== The builder =============================================================


class PipelineBuilder:
    """
    A pipeline assembled from the workspace's catalog.

    See the module docstring for the shape of a build. Every refusal names
    what the catalog declares instead.
    """

    def __init__(
        self,
        project_id: str,
        *,
        workspace: str = '.',
        name: Optional[str] = None,
        description: Optional[str] = None,
        catalog: Optional[Catalog] = None,
    ) -> None:
        """
        Start a pipeline.

        Args:
            project_id: The pipeline's permanent short id (one dot-free
                segment of letters, digits, ``_`` or ``-``).
            workspace: The workspace whose catalog to build from.
            name: Display name.
            description: Store description.
            catalog: A catalog already read (tests, or several builders over
                one workspace).

        Raises:
            BuilderError: The id is not one short segment, or the workspace
                has no vendored catalog.
        """
        if not project_id or not all(ch.isalnum() or ch in '_-' for ch in project_id):
            raise BuilderError(f"project_id '{project_id}' must be one dot-free segment of letters, digits, _ or -")
        self.project_id = project_id
        self.name = name
        self.description = description
        self.catalog = catalog or Catalog(workspace)
        self.components: List[Component] = []
        self.parameters: Dict[str, Any] = {}
        self._source: Optional[str] = None
        self._counts: Dict[str, int] = {}

    # ---- the pipeline ---------------------------------------------------------

    def add(self, provider: str, *, id: Optional[str] = None, **settings: Any) -> Component:
        """
        Add one component the catalog lists.

        Args:
            provider: The component name as the catalog lists it.
            id: Its id in the pipeline; numbered after the provider
                (``agent_rocketride_1``) when absent, as the canvas numbers
                them.
            **settings: Configuration, checked as :meth:`Component.set`
                checks it.

        Returns:
            The component.

        Raises:
            BuilderError: An unlisted component, a duplicate id, or a
                setting the component does not declare. A refused add
                leaves the builder as it was: the same id can be added
                again.
        """
        self.catalog.entry(provider)
        numbered = id is None
        count = self._counts.get(provider, 0) + 1
        if id is None:
            id = f'{provider}_{count}'
        if any(component.id == id for component in self.components):
            raise BuilderError(f"this pipeline already has a component '{id}'")
        component = Component(self, id, provider)
        # Settings are checked before the component joins the pipeline or
        # spends a number, so a refused setting can be corrected and retried
        if settings:
            component.set(**settings)
        self.components.append(component)
        if numbered:
            self._counts[provider] = count
        return component

    def _own(self, component: Component) -> None:
        """
        Refuse a component this builder did not add.

        Args:
            component: The component a method was handed.

        Raises:
            BuilderError: Another builder made it.
        """
        if not any(added is component for added in self.components):
            raise _not_added(component)

    def start_at(self, component: Component) -> 'PipelineBuilder':
        """
        Name the component a run starts at (the pipeline's ``source``).

        Args:
            component: The source component.

        Returns:
            This builder.

        Raises:
            BuilderError: The component is not a source, or another builder
                made it.
        """
        self._own(component)
        class_types = self.catalog.entry(component.provider).get('classType') or []
        if 'source' not in class_types:
            raise BuilderError(f"'{component.provider}' is not a source: it is {', '.join(class_types) or 'untyped'}")
        self._source = component.id
        return self

    def expose(self, name: str, component: Component, key: str, *, required: bool = False) -> 'PipelineBuilder':
        """
        Expose one setting as a per-call parameter under a public name.

        Only a ``param``-flagged leaf may be exposed, which is what the
        catalog's ``params`` list carries. ``required`` says a run must be
        given the value: the screens that collect parameters refuse to save
        without one.

        Args:
            name: The public name a caller passes (``[A-Za-z0-9_]+``).
            component: The component whose setting is exposed.
            key: The setting, by its schema path, or by its final name when
                that names one parameter only.
            required: Whether a run must be given a value.

        Returns:
            This builder.

        Raises:
            BuilderError: A malformed public name, a name already exposed, a
                component another builder made, a leaf that is not a
                per-call parameter, or a final name several parameters share.
        """
        self._own(component)
        if not PUBLIC_NAME.fullmatch(name):
            raise BuilderError(f"parameter name '{name}' must match [A-Za-z0-9_]+")
        if name in self.parameters:
            raise BuilderError(f"'{name}' is already exposed by this pipeline")
        allowed = self.catalog.params(component.provider)
        if allowed is None:
            raise BuilderError(
                f"this workspace's schema for '{component.provider}' carries no parameter list, so "
                f'none can be checked: {REPROVISION}'
            )
        # The caller may name the leaf by its path or by the short key a
        # .pipe stores; the map's target is what resolve_call_params reads.
        # A path is exact and wins; a short key shared by several leaves is
        # refused, naming them, since picking one would expose a leaf the
        # caller may not have meant
        match: Optional[str] = key if key in allowed else None
        if match is None:
            short = sorted({path for path in allowed if path.rsplit('.', 1)[-1] == key})
            if len(short) > 1:
                raise BuilderError(f'{key} is ambiguous: name one of {", ".join(short)}')
            match = short[0] if short else None
        if match is None:
            offers = ', '.join(allowed) or 'none'
            raise BuilderError(f"'{component.provider}.{key}' is not a per-call parameter; it exposes: {offers}")
        target = f'{component.id}.{match}'
        self.parameters[name] = {'target': target, 'required': True} if required else target
        return self

    def build(self) -> Dict[str, Any]:
        """
        The pipeline as a plain dict, in the format the server reads.

        Returns:
            The pipeline for ``client.use(pipeline=...)``, ``submit`` or a
            ``.pipe`` file. Field order is the file format's own.

        Raises:
            BuilderError: The pipeline has no components, or names a source
                it does not contain.
        """
        if not self.components:
            raise BuilderError('this pipeline has no components')
        source = self._source
        if source is None:
            sources = [
                c for c in self.components if 'source' in (self.catalog.entry(c.provider).get('classType') or [])
            ]
            if len(sources) == 1:
                source = sources[0].id
            elif len(sources) > 1:
                raise BuilderError(
                    'this pipeline has more than one source: name the one a run starts at with start_at()'
                )
        out: Dict[str, Any] = {'components': [component.as_dict() for component in self.components]}
        if self.parameters:
            out['parameters'] = dict(self.parameters)
        if source is not None:
            out['source'] = source
        if self.name:
            out['name'] = self.name
        if self.description:
            out['description'] = self.description
        out['project_id'] = self.project_id
        out['viewport'] = {'x': 0, 'y': 0, 'zoom': 1}
        out['schema'] = PIPELINE_SCHEMA
        out['version'] = PIPELINE_VERSION
        return out

    def to_json(self, indent: int = 2) -> str:
        """
        The pipeline as the text of a ``.pipe`` file.

        Args:
            indent: JSON indent.

        Returns:
            The file's text, newline-terminated.
        """
        return json.dumps(self.build(), indent=indent) + '\n'

    # ---- what the catalog offers ---------------------------------------------

    def choices(self, class_type: Optional[str] = None) -> List[str]:
        """
        The components this workspace offers, for a caller choosing one.

        Args:
            class_type: Only those carrying this catalog classType
                (``source``, ``agent``, ``tool``, ``llm``...).

        Returns:
            The component names, sorted.
        """
        out: List[str] = []
        for name, entry in self.catalog.entries.items():
            types: Sequence[Any] = entry.get('classType') or []
            if class_type is None or class_type in types:
                out.append(name)
        return sorted(out)
