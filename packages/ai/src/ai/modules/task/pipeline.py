"""Pipeline utility functions: the format marker, source resolution, and the refusals of what no pipeline holds."""

import math
import re
from typing import Any, Callable, Collection, Dict, List, Optional

#: The pipeline format marker: every pipeline document carries it as its root ``schema``.
PIPELINE_FORMAT_SCHEMA = 2

#: The provider of a note: the entry the canvas keeps in a pipeline's components for a sticky note.
NOTE_PROVIDER = 'annotation'

#: The refusal of a pipeline in hand (validate, start, publish) without the marker.
FORMAT_MARKER_MISSING = 'This pipeline was saved without its format marker: add "schema": 2 to the pipeline'

#: The refusal of a registry version's start without the marker.
FORMAT_MARKER_MISSING_VERSION = (
    'This pipeline version was saved without its format marker: add "schema": 2 to the pipeline and publish it again'
)


def is_format_marker(marker: Any) -> bool:  # noqa: ANN401
    """
    Whether a ``schema`` value is the format marker: a number with an integer value of at least 2.

    ``2`` and ``2.0`` are one JSON number (Python's json keeps 2.0 a float where a JavaScript reader of the
    same file sends 2), so both are the marker, as they are to the engine; a later format raises the number.
    A fraction, a number below 2, NaN, an infinity, a bool, a string and None are not. The value is judged
    as a double, as the engine and a JavaScript reader hold it, so an integer too large for one (an
    infinity to them) is refused here too.

    Args:
        marker: The root ``schema`` member as ``json.loads`` read it, or None when there is none.

    Returns:
        True when the value is the marker.
    """
    # The type is tested exactly, not with isinstance: a bool is an int here and True must not read as a number
    if type(marker) not in (int, float):
        return False

    # The value as a double: an int beyond its range overflows, as it does for the engine and JSON.parse
    try:
        value = float(marker)
    except OverflowError:
        return False

    # The marker rule, in one place: a number with an integer value, at least 2
    return math.isfinite(value) and value.is_integer() and value >= PIPELINE_FORMAT_SCHEMA


def format_marker_problem(
    pipeline: Any,  # noqa: ANN401
    version: bool = False,
    source: Optional[str] = None,
) -> Optional[str]:
    """
    Why a pipeline cannot be taken for its format, or None when it carries the marker.

    The marker is the root ``schema`` member, a number with an integer value of
    at least :data:`PIPELINE_FORMAT_SCHEMA` (:func:`is_format_marker`): ``2``
    and ``2.0`` are the marker. A pipeline without it was saved in an older
    format, which the server no longer reads.

    Args:
        pipeline: The pipeline document (flat: the root holds ``components``).
        version: The pipeline is a registry version being started, whose
            refusal says to publish again.
        source: The source the request names, which overrides the pipeline's own (:func:`node_name_problem`).

    Returns:
        The refusal sentence, or None.
    """
    marker = pipeline.get('schema') if isinstance(pipeline, dict) else None

    # The refusal names the marker to write; any marker the rule takes passes
    if is_format_marker(marker):
        problem = node_name_problem(pipeline, source)
        return f'{problem}{NODE_NAME_VERSION_SUFFIX}' if problem and version else problem
    return FORMAT_MARKER_MISSING_VERSION if version else FORMAT_MARKER_MISSING


#: What a registry version's refusal adds: the version cannot be edited, so it is published again.
NODE_NAME_VERSION_SUFFIX = ', and publish the pipeline again'


def node_name_problem(
    pipeline: Any,  # noqa: ANN401
    source: Optional[str] = None,
    sources: Optional[Collection[str]] = None,
) -> Optional[str]:
    """
    Why a pipeline cannot be taken for how it names a node, or None when every node is named in full.

    A node has one name, its id on the rail: ``<developerId>.<name>`` (``rocketride.webhook``,
    ``acme.my_node``). A component's ``provider`` is that name. A source's ``config.type``, when it holds
    one, is the name the engine loads the source by, so it is the same name. The source is the component the
    run uses: the one the request names, else the one the pipeline's ``source`` names, mode or none; only it
    is loaded by its type. When neither names one, it is any whose mode is ``Source`` in any case, which the
    run takes as its source or refuses. A caller that checks a pipe for every start it can be given (publish,
    app deploy) passes ``sources``, and each of those is checked as a source in the one pass over the
    components. A name with no namespace (``webhook``) was written
    for an older server, which this one no longer reads.

    A component that is not an object, or whose provider is not a string, is not named here: the
    component checks refuse it in their own words. Neither is a canvas note (:func:`is_note`), which names no
    node and so has no namespace to be missing.

    Args:
        pipeline: The pipeline document (flat: the root holds ``components``).
        source: The source the request names, which overrides the pipeline's own.
        sources: Every source to check instead (the ids a start can name); ``source`` is then not read.

    Returns:
        The refusal sentence of the first such component, or None.
    """
    from ai.account.node_deploy import PLATFORM_NAMESPACE

    # The source of this run, as a start resolves it: the request's, else the pipeline's
    if not source and isinstance(pipeline, dict):
        source = pipeline.get('source')

    components = pipeline.get('components') if isinstance(pipeline, dict) else None
    for position, component in enumerate(components if isinstance(components, list) else [], start=1):
        if not isinstance(component, dict) or is_note(component):
            continue
        provider = component.get('provider')
        if not isinstance(provider, str) or not provider:
            continue
        component_id = component.get('id')
        name = f'"{component_id}"' if isinstance(component_id, str) and component_id else str(position)
        if '.' not in provider:
            return (
                f'Pipeline component {name} names its node "{provider}" without its namespace: write the '
                f'node\'s full name, "{PLATFORM_NAMESPACE}.{provider}" for a node the platform ships'
            )
        # The source the engine loads by its type: the named one, whatever its mode (another component's type
        # is its own setting); with none named, any whose mode is "source" in any case
        config = component.get('config')
        config = config if isinstance(config, dict) else {}
        if sources:
            is_source = isinstance(component_id, str) and component_id in sources
        elif source:
            is_source = component_id == source
        else:
            is_source = str(config.get('mode', '')).lower() == 'source' or is_implicit_source_node(provider)
        source_type = config.get('type') if is_source else None
        if isinstance(source_type, str) and source_type.lower() != provider.lower():
            return (
                f'Pipeline component {name} is a source whose "type" is "{source_type}": write the node\'s '
                f'full name there too, "{provider}"'
            )
    return None


class MultipleSourcesError(ValueError):
    """Source inference requires an explicit choice between multiple source components."""


#: The engine's environment macro, lower-cased: a string the engine's macro expansion
#: (engine-core apLib/util/Vars.hpp expandEnvInplace) finds starting with ``$ENV[NAME,...]``
#: becomes the TASK PROCESS's value of each NAME. The engine expands every string of a task's
#: JSON this way (engLib/task/core/execute.cpp executeTask: value.expandTree).
ENGINE_ENV_MACRO = '$env['

#: A ``%name%`` macro the engine expands first (``%%`` is one ``%``), to the variable's value: nothing,
#: or text (``%trace%`` is the task's --trace value, engLib/core/init.cpp:136), so the check treats each
#: as able to stand for any text.
_ENGINE_VAR_MACRO = re.compile(r'%[^%]*%')

#: Why every engine refuses an environment macro. Fixed: it names the component and the field, never a value.
ENGINE_ENV_MACRO_REFUSED = (
    '{where} holds $ENV[...], which the engine would read from its own environment; no engine takes '
    'one. Put the value in the node’s settings or its connection.'
)


def _holds_engine_env_macro(text: str) -> bool:
    """
    Whether the engine's macro expansion could read the environment for ``text``.

    The engine's own trigger is a string that starts with ``$ENV[`` (case-sensitive) after its ``%name%``
    macros are substituted (engine-core apLib/util/Vars.hpp expandInplace, then expandEnvInplace). This
    check is wider so it is never narrower. The rule, in one sentence: refuse when, any case, the text's
    own characters, with each ``%name%`` standing for any text (none included), can spell ``$ENV[``
    anywhere with at least one of its five characters written in the text itself. So ``$ENV[X]``,
    ``$%trace%[X]``, ``%trace%ENV[X]``, ``$E%x%V[X]`` and ``$%a%%b%[X]`` are refused (and, at the cost
    of a rare false refusal, ``%execPath%[0]``), and ``%execPath%/models`` or ``costs 5%`` are not. The
    engine pairs ``%`` signs left to right as this check does (Vars.hpp:46-79), so the two agree on every
    macro up to the first unknown one, whose text (and its ``%``, in no spelling) stays in the string: the
    engine's trigger, at the string's start, lies before it. ``%%`` is one ``%`` to the engine and a macro
    here, which only refuses more. A ``%name%`` alone never spells all five: that would need a variable
    whose value holds ``$ENV[`` itself, and the one value a pipeline chooses, ``%trace%``, is held to the
    engine's trace level names on a hosted engine (task_engine ``CONST_TRACE_LEVELS``).

    Args:
        text: A key or a string value of the pipeline.

    Returns:
        True when the engine could expand an environment variable into it.
    """
    if '%' not in text and _MACRO_MARK not in text:
        return '$' in text and ENGINE_ENV_MACRO in text.lower()
    lower = text.lower()
    marked = _ENGINE_VAR_MACRO.sub(_MACRO_MARK, lower) if '%' in lower else lower
    if ENGINE_ENV_MACRO in marked:
        return True
    if _MACRO_MARK not in marked:
        return False
    return any(needle in marked for needle in _ENGINE_ENV_MACRO_NEEDLES)


#: What each ``%name%`` becomes before the spellings are looked for (a text's own NUL counts as one too,
#: which only refuses more).
_MACRO_MARK = '\x00'


def _engine_env_macro_needles() -> tuple:
    """
    Minimal literal substrings equivalent to every spelling that uses at least one macro mark.

    Any match of ``ENGINE_ENV_MACRO`` with at least one character written and at least one macro mark
    splits on ``_MACRO_MARK`` into non-empty contiguous slices of ``ENGINE_ENV_MACRO``: a proper prefix
    followed by a mark, a proper suffix preceded by a mark, or an interior slice bounded by marks on
    both sides. Searching for those fixed literals with C-speed substring containment matches the exact
    same language as all 31 regex spellings in linear time without regex alternation overhead.
    """
    length = len(ENGINE_ENV_MACRO)
    needles = []
    for end in range(1, length):
        needles.append(f'{ENGINE_ENV_MACRO[:end]}{_MACRO_MARK}')
    for start in range(1, length):
        needles.append(f'{_MACRO_MARK}{ENGINE_ENV_MACRO[start:]}')
    for start in range(1, length - 1):
        for end in range(start + 1, length):
            needles.append(f'{_MACRO_MARK}{ENGINE_ENV_MACRO[start:end]}{_MACRO_MARK}')
    return tuple(needles)


_ENGINE_ENV_MACRO_NEEDLES = _engine_env_macro_needles()


def engine_env_macro_errors(pipeline: Dict[str, Any]) -> list:
    """
    Every place a pipeline holds the engine's ``$ENV[...]`` macro: every engine refuses them.

    The engine expands every string of a task's JSON, so a value starting with ``$ENV[NAME]`` would become
    the task process's value of NAME: on a hosted engine, whatever the platform left in a task's
    environment; on a self-hosted one, the operator's. A pipeline reads neither. Keys and values are both read, at any depth, in the whole pipeline (components, their
    config, and the pipeline's own fields), each named by its component and path,
    never by its text: a key that holds the macro is named ``<key N>`` (its 0-based position in its
    mapping), in its own entry and in the path of everything under it.

    Args:
        pipeline: The pipeline dict.

    Returns:
        Error entries ``{id, message}``; empty when no string holds the macro.
    """
    return _field_errors(pipeline, _holds_engine_env_macro, ENGINE_ENV_MACRO_REFUSED)


#: Maximum number of field errors collected by ``engine_env_macro_errors`` or ``non_finite_number_errors``.
MAX_FIELD_ERRORS = 50


def _field_errors(pipeline: Dict[str, Any], refused: Callable[[str], bool], sentence: str) -> list:
    """
    One refusal per string of the pipeline that ``refused`` refuses: each key and value, at any depth.

    Every component is walked whole and named by its id; then everything else the pipeline holds, named
    ``pipeline``. A field is named by its component and path, never by its text: a refused key is named
    ``<key N>`` (its 0-based position in its mapping), in its own entry and in the path of everything under it.
    Bounded at ``MAX_FIELD_ERRORS`` entries so large invalid pipelines return a bounded refusal.

    Args:
        pipeline: The pipeline dict.
        refused: Whether a string holds what is refused.
        sentence: The refusal, with ``{where}`` (``<component>: <path>``).

    Returns:
        Error entries ``{id, message}``, in the pipeline's order.
    """
    errors: list = []
    truncated = False

    def add(owner: str, path: str) -> None:
        nonlocal truncated
        if len(errors) < MAX_FIELD_ERRORS:
            errors.append({'id': owner, 'message': sentence.format(where=f'{owner}: {path}')})
        elif not truncated:
            truncated = True
            errors.append({'message': f'Additional field errors omitted (showing first {MAX_FIELD_ERRORS})'})

    def walk(value: Any, owner: str, path: str) -> None:  # noqa: ANN401
        if truncated:
            return
        if isinstance(value, str):
            if refused(value):
                add(owner, path)
        elif isinstance(value, dict):
            for position, (key, item) in enumerate(value.items()):
                if truncated:
                    return
                # A key holding something refused is named by its position, never its text, here and below it
                held = isinstance(key, str) and refused(key)
                segment = f'<key {position}>' if held else str(key)
                child = f'{path}.{segment}' if path else segment
                if held:
                    add(owner, child)
                    if truncated:
                        return
                walk(item, owner, child)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                if truncated:
                    return
                walk(item, owner, f'{path}[{index}]' if path else f'[{index}]')

    # Step 1: each component, named by its id
    components = pipeline.get('components') or []
    for index, component in enumerate(components if isinstance(components, list) else []):
        if truncated:
            break
        named = component if isinstance(component, dict) else {}
        owner = str(named.get('id') or named.get('provider') or f'component {index}')
        walk(component, owner, '')

    # Step 2: everything else the pipeline holds
    if not truncated:
        walk({key: value for key, value in pipeline.items() if key != 'components'}, 'pipeline', '')
    return errors


#: Why a number JSON cannot hold is refused. It names the place, never the value.
NON_FINITE_NUMBER_REFUSED = (
    '{where} holds NaN or an infinity, which is not a number JSON can hold: no JSON reader takes it, the engine '
    'included. Write a finite number.'
)


def non_finite_number_errors(pipeline: Dict[str, Any]) -> list:
    """
    Every place a pipeline holds NaN, Infinity or -Infinity (or a literal too large for a float, read as one).

    Python's JSON reader takes these and its writer writes them back, but no JSON standard has them: the CLI's own
    reader, the TypeScript client's ``JSON.parse`` and the engine's reader all refuse them. Every value is read, at
    any depth, each named by its component and path as :func:`engine_env_macro_errors` names a field. Bounded at
    ``MAX_FIELD_ERRORS`` entries so large invalid pipelines return a bounded refusal.

    Args:
        pipeline: The pipeline dict.

    Returns:
        Error entries ``{id, message}``, in the pipeline's order; empty when every number is finite.
    """
    errors: list = []
    truncated = False

    def walk(value: Any, owner: str, path: str) -> None:  # noqa: ANN401
        """
        Add an error to ``errors`` for each non-finite float in ``value``, at any depth.

        Args:
            value: The value to read: a scalar, or a dict, list or tuple whose items are read in turn.
            owner: What the error is named by: the component's id, or ``pipeline`` for the rest of it.
            path: Where ``value`` sits under ``owner`` (``config.limits[0]``); '' at the top.

        Returns:
            None: the errors are appended to ``errors``.
        """
        nonlocal truncated
        if truncated:
            return
        # A bool is a number to Python, never to JSON: only a float can be NaN or an infinity
        if isinstance(value, float) and not math.isfinite(value):
            if len(errors) < MAX_FIELD_ERRORS:
                errors.append({'id': owner, 'message': NON_FINITE_NUMBER_REFUSED.format(where=f'{owner}: {path}')})
            elif not truncated:
                truncated = True
                errors.append({'message': f'Additional field errors omitted (showing first {MAX_FIELD_ERRORS})'})
        elif isinstance(value, dict):
            for key, item in value.items():
                if truncated:
                    return
                walk(item, owner, f'{path}.{key}' if path else str(key))
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                if truncated:
                    return
                walk(item, owner, f'{path}[{index}]' if path else f'[{index}]')

    # Step 1: each component, named by its id, as the macro check names one
    components = pipeline.get('components') or []
    for index, component in enumerate(components if isinstance(components, list) else []):
        if truncated:
            break
        named = component if isinstance(component, dict) else {}
        walk(component, str(named.get('id') or named.get('provider') or f'component {index}'), '')

    # Step 2: everything else the pipeline holds
    if not truncated:
        walk({key: value for key, value in pipeline.items() if key != 'components'}, 'pipeline', '')
    return errors


def _json_kind(value: Any) -> str:  # noqa: ANN401
    """What a JSON value is, as a sentence names it (``null``, an array, a string, a number, a boolean)."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'a boolean'
    if isinstance(value, (int, float)):
        return 'a number'
    if isinstance(value, str):
        return 'a string'
    if isinstance(value, list):
        return 'an array'
    return 'an object' if isinstance(value, dict) else type(value).__name__


def component_config(component: Any, position: int) -> Dict[str, Any]:  # noqa: ANN401
    """
    A pipeline component's ``config``: the object it holds, or an empty one when it has none or holds ``null``.

    ``null`` reads as empty here, as the validator's own config check (``cmd_misc``) reads it, so the source
    search passes over it; the engine's validate, which every validate and every start runs, then refuses a
    component whose config is not an object, naming it. Any other value that is not an object is malformed,
    and is refused here.

    Args:
        component: One entry of the pipeline's ``components``.
        position: The entry's place in that list, counted from 1, which names a component with no id.

    Returns:
        The component's config object.

    Raises:
        ValueError: The component is not an object, or its ``config`` is neither an object nor ``null``. The
            sentence names the component, never a value of its config.
    """
    if not isinstance(component, dict):
        raise ValueError(f'Pipeline component {position} must be an object, not {_json_kind(component)}')
    config = component.get('config')
    if config is None:
        return {}
    if not isinstance(config, dict):
        component_id = component.get('id')
        name = f'"{component_id}"' if isinstance(component_id, str) and component_id else str(position)
        raise ValueError(f'Pipeline component {name}: its "config" must be an object, not {_json_kind(config)}')
    return config


def is_note(component: Any) -> bool:  # noqa: ANN401
    """
    Whether a component entry is a note, not a node.

    The canvas keeps a sticky note in a pipeline's ``components``, so the document it saves holds its notes: an
    entry whose provider is ``annotation``. It names no service and nothing is wired to it. The provider is what
    tells, as in the engine (``PipelineConfig::isNote``): it is the one field every reader of a component already
    reads, and a pipeline written without the canvas has no ``ui``.

    Args:
        component: One entry of a pipeline's ``components``.

    Returns:
        True for a note.
    """
    return isinstance(component, dict) and component.get('provider') == NOTE_PROVIDER


def without_notes(pipeline: Dict[str, Any]) -> Dict[str, Any]:
    """
    A pipeline as it is checked and run: the same document without its notes.

    A note is not a node, so nothing that checks, keys, loads or lists a pipeline's components may meet one. This
    is applied where a pipeline is taken in to be validated, checked for publish, or put on a control to start,
    and everything after that point reads the result. The document itself keeps its notes: what is stored, what
    is published as a version and what validate answers back are the caller's own.

    Args:
        pipeline: The flat pipeline (``components``).

    Returns:
        ``pipeline`` itself when it holds no note (or no components list); else a shallow copy whose
        ``components`` leave the notes out. The components kept are the same objects.
    """
    components = pipeline.get('components') if isinstance(pipeline, dict) else None
    if not isinstance(components, list) or not any(is_note(component) for component in components):
        return pipeline
    return {**pipeline, 'components': [component for component in components if not is_note(component)]}


_SOURCE_CLASS_TYPE = 'source'


def _short_property_name(name: Any) -> Optional[str]:
    if not isinstance(name, str) or not name:
        return None
    return name.rsplit('.', 1)[-1]


def _resolved_property_name(prop: Any, prop_defs: Dict[str, Any]) -> Optional[str]:
    if isinstance(prop, str):
        original_id: Optional[str] = prop
        field: Dict[str, Any] = {}
        next_id: Optional[str] = prop
    elif isinstance(prop, dict):
        base = prop.get('base')
        if isinstance(base, str) and base:
            original_id = base
            field = {k: v for k, v in prop.items() if k != 'base'}
            next_id = base
        else:
            return _short_property_name(prop.get('name'))
    else:
        return None

    followed = set()
    while next_id and next_id not in followed:
        followed.add(next_id)
        resolved = prop_defs.get(next_id)
        if not isinstance(resolved, dict):
            break
        merged = {k: v for k, v in resolved.items() if k != 'base'}
        merged.update(field)
        field = merged
        parent = resolved.get('base')
        next_id = parent if isinstance(parent, str) and parent else None

    explicit = field.get('name')
    return _short_property_name(explicit if isinstance(explicit, str) and explicit else original_id)


def _declares_top_level_mode(definition: Dict[str, Any]) -> bool:
    raw_defs = definition.get('propertyDefinitions')
    prop_defs = raw_defs if isinstance(raw_defs, dict) else {}
    return any(_resolved_property_name(prop, prop_defs) == 'mode' for prop in definition.get('properties') or [])


def is_implicit_source_node(provider: Any) -> bool:
    """Whether ``provider`` is a ``source`` node whose schema declares no top-level ``mode`` property."""
    if not isinstance(provider, str) or not provider:
        return False
    from rocketlib import IJson, getServiceDefinition, getServiceSchema

    from . import node_store

    schema: Optional[Dict[str, Any]] = None
    definition = getServiceDefinition(provider)
    if definition is not None:
        definition = IJson.toDict(definition)
        raw_schema = getServiceSchema(provider)
        schema = IJson.toDict(raw_schema) if raw_schema is not None else None
    else:
        definition = node_store.served(provider)
        try:
            schema = node_store.schema(provider)
        except KeyError:
            schema = None
    if not isinstance(definition, dict):
        return False
    class_types = definition.get('classType')
    if isinstance(class_types, str):
        class_types = [class_types]
    if not (isinstance(class_types, list) and _SOURCE_CLASS_TYPE in class_types):
        return False
    if isinstance(schema, dict) and isinstance(schema.get('properties'), list):
        return not any(isinstance(prop, dict) and prop.get('name') == 'mode' for prop in schema['properties'])
    return not _declares_top_level_mode(definition)


def resolve_implied_source(pipeline: Dict[str, Any]) -> Optional[str]:
    """Find the implied source component from a pipeline's components list.

    Prefers explicit ``config.mode == 'Source'`` markers; when none are marked,
    falls back to components whose provider is a ``source`` node whose schema
    declares no top-level ``mode`` property.

    Returns:
        The source component ID, or None if no source component found.

    Raises:
        MultipleSourcesError: If the chosen candidate set has multiple source components.
        ValueError: If a component or its config is not an object.
    """
    marked: List[Optional[str]] = []
    implicit: List[Optional[str]] = []
    for position, component in enumerate(pipeline.get('components', []), start=1):
        config = component_config(component, position)
        if config.get('mode', '') == 'Source':
            marked.append(component.get('id', None))
        elif is_implicit_source_node(component.get('provider')):
            implicit.append(component.get('id', None))
    candidates = marked or implicit
    if len(candidates) > 1:
        raise MultipleSourcesError('Pipeline has multiple source components, please specify one explicitly')
    return candidates[0] if candidates else None
