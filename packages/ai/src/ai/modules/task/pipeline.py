"""Pipeline utility functions for source resolution and variable substitution."""

import json
import re
from typing import Dict, Any, Optional

# Only environment variables with this prefix are permitted to resolve in pipelines.
# All other env vars are blocked to prevent exfiltration of secrets via ${VAR} expansion.
ALLOWED_ENV_PREFIX = 'ROCKETRIDE_'

# A ``${NAME}`` placeholder in the serialized pipeline
PLACEHOLDER = re.compile(r'\$\{([^}]+)\}')

#: The pipeline format marker: every pipeline document carries it as its root ``schema``.
PIPELINE_FORMAT_SCHEMA = 2

#: The refusal of a pipeline in hand (validate, start, publish) without the marker.
FORMAT_MARKER_MISSING = 'This pipeline was saved without its format marker: add "schema": 2 to the pipeline'

#: The refusal of a registry version's start without the marker.
FORMAT_MARKER_MISSING_VERSION = (
    'This pipeline version was saved without its format marker: add "schema": 2 to the pipeline and publish it again'
)


def format_marker_problem(pipeline: Any, version: bool = False) -> Optional[str]:  # noqa: ANN401
    """
    Why a pipeline cannot be taken for its format, or None when it carries the marker.

    The marker is the root ``schema`` member, exactly the number
    :data:`PIPELINE_FORMAT_SCHEMA` (a bool is no number here). A pipeline
    without it was saved in an older format, which the server no longer
    reads.

    Args:
        pipeline: The pipeline document (flat: the root holds ``components``).
        version: The pipeline is a registry version being started, whose
            refusal says to publish again.

    Returns:
        The refusal sentence, or None.
    """
    marker = pipeline.get('schema') if isinstance(pipeline, dict) else None
    if type(marker) is int and marker == PIPELINE_FORMAT_SCHEMA:
        return None
    return FORMAT_MARKER_MISSING_VERSION if version else FORMAT_MARKER_MISSING


class MultipleSourcesError(ValueError):
    """Source inference requires an explicit choice between multiple source components."""


def resolve_pipeline_env(pipeline: Dict[str, Any], env: Dict[str, str]) -> Dict[str, Any]:
    """Replace ``${KEY}`` placeholders in a pipeline dict with environment values.

    Only variables whose names start with :data:`ALLOWED_ENV_PREFIX` are
    resolved.  All other references are replaced with ``<REDACTED>`` to
    prevent secret exfiltration.

    Args:
        pipeline: Pipeline configuration dictionary.
        env: Merged environment dict (e.g. .env → org → team → user secrets).

    Returns:
        New dictionary with resolved environment variables.
    """
    pipeline_str = json.dumps(pipeline)

    def replacer(match: re.Match) -> str:
        env_var = match.group(1)
        if env_var.startswith(ALLOWED_ENV_PREFIX):
            value = env.get(env_var, match.group(0))
            if value == match.group(0):
                return value  # placeholder not found — keep as-is
            return json.dumps(value)[1:-1]  # escape but strip outer quotes
        return '<REDACTED>'

    resolved_str = PLACEHOLDER.sub(replacer, pipeline_str)
    return json.loads(resolved_str)


def validate_placeholders(pipeline: Dict[str, Any]) -> list:
    """
    Check where a pipeline uses ``${...}`` placeholders (plan 6.2).

    A placeholder is legal in exactly one place: a component's CONFIG value,
    naming a ``ROCKETRIDE_*`` variable the caller's environment fills at run
    time. Anywhere else (a component id, a provider, a connection, the source)
    it would change what the pipeline IS per caller, which a shared engine
    cannot be; a name outside the ``ROCKETRIDE_`` prefix would reach into the
    server's own environment.

    Args:
        pipeline: The pipeline dict.

    Returns:
        Error entries ``{id, message}``; empty when every placeholder is legal.
    """
    errors = []
    components = pipeline.get('components') or []
    # Step 1: the pipeline's STRUCTURE outside the components: the source
    # names a component and is part of the address, so it cannot vary per
    # caller (display fields such as name/description are not checked here;
    # diagnostics a client sends along are not pipeline content)
    for name in PLACEHOLDER.findall(json.dumps({'source': pipeline.get('source')})):
        errors.append(
            {'id': 'pipeline', 'message': f'placeholder ${{{name}}} is only allowed in a component config value'}
        )
    for component in components:
        if not isinstance(component, dict):
            continue
        component_id = str(component.get('id') or component.get('provider') or 'component')
        shell = {k: v for k, v in component.items() if k != 'config'}
        for name in PLACEHOLDER.findall(json.dumps(shell)):
            errors.append(
                {'id': component_id, 'message': f'placeholder ${{{name}}} is only allowed in a component config value'}
            )
        # Step 2: inside config values, the name must be the caller's environment
        for name in PLACEHOLDER.findall(json.dumps(component.get('config') or {})):
            if not name.startswith(ALLOWED_ENV_PREFIX):
                errors.append(
                    {
                        'id': component_id,
                        'message': f'placeholder ${{{name}}} must name a {ALLOWED_ENV_PREFIX}* variable',
                    }
                )
    return errors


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
    'one. Put the value in the node’s settings or its connection, or name a ROCKETRIDE_ variable of your org, '
    'team or user as ${{ROCKETRIDE_NAME}}.'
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
    marked = _ENGINE_VAR_MACRO.sub(_MACRO_MARK, text.lower())
    return _ENGINE_ENV_SPELLINGS.search(_MACRO_RUN.sub(_MACRO_MARK, marked)) is not None


#: What each ``%name%`` becomes before the spellings are looked for (a text's own NUL counts as one too,
#: which only refuses more).
_MACRO_MARK = '\x00'

#: A run of marks. The spellings only ask for "one or more" or "any number" of marks between characters,
#: so a run means what one mark means; collapsing it first keeps the search linear, where a long run of
#: ``%%`` would otherwise backtrack cubically (2,000 macros took 20 s).
_MACRO_RUN = re.compile(f'{_MACRO_MARK}+')


def _engine_env_spellings() -> 're.Pattern[str]':
    """
    Every way a text, its macros marked, can spell the engine's environment macro (``_holds_engine_env_macro``).

    One alternative per choice of which of the five characters the text writes itself (at least one): each
    of those is the character, each run of the others is one or more macros, and any number of macros (each
    standing for nothing) may sit between.

    Returns:
        The compiled alternatives.
    """
    alternatives = []
    for written in range(1, 2 ** len(ENGINE_ENV_MACRO)):
        parts: list = []
        for index, char in enumerate(ENGINE_ENV_MACRO):
            if written >> index & 1:
                parts.append(re.escape(char))
            elif not parts or parts[-1] != f'{_MACRO_MARK}+':
                parts.append(f'{_MACRO_MARK}+')
        alternatives.append(f'{_MACRO_MARK}*'.join(parts))
    return re.compile('|'.join(alternatives))


_ENGINE_ENV_SPELLINGS = _engine_env_spellings()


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
        pipeline: The pipeline dict, as written or with its placeholders resolved.

    Returns:
        Error entries ``{id, message}``; empty when no string holds the macro.
    """
    errors: list = []

    def walk(value: Any, owner: str, path: str) -> None:
        if isinstance(value, str):
            if _holds_engine_env_macro(value):
                errors.append({'id': owner, 'message': ENGINE_ENV_MACRO_REFUSED.format(where=f'{owner}: {path}')})
        elif isinstance(value, dict):
            for position, (key, item) in enumerate(value.items()):
                # A key holding the macro is named by its position, never its text, here and below it
                matched = isinstance(key, str) and _holds_engine_env_macro(key)
                segment = f'<key {position}>' if matched else str(key)
                child = f'{path}.{segment}' if path else segment
                if matched:
                    errors.append({'id': owner, 'message': ENGINE_ENV_MACRO_REFUSED.format(where=f'{owner}: {child}')})
                walk(item, owner, child)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(item, owner, f'{path}[{index}]' if path else f'[{index}]')

    # Step 1: each component, named by its id
    components = pipeline.get('components') or []
    for index, component in enumerate(components if isinstance(components, list) else []):
        named = component if isinstance(component, dict) else {}
        owner = str(named.get('id') or named.get('provider') or f'component {index}')
        walk(component, owner, '')

    # Step 2: everything else the pipeline holds
    walk({key: value for key, value in pipeline.items() if key != 'components'}, 'pipeline', '')
    return errors


def references_env(pipeline: Dict[str, Any]) -> bool:
    """Whether the pipeline has a ``${...}`` placeholder that resolves from the environment.

    Others are redacted by :func:`resolve_pipeline_env` whatever the environment holds.
    """
    return any(name.startswith(ALLOWED_ENV_PREFIX) for name in PLACEHOLDER.findall(json.dumps(pipeline)))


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


def resolve_implied_source(pipeline: Dict[str, Any]) -> Optional[str]:
    """Find the implied source component from a pipeline's components list.

    Scans components for exactly one with config.mode == 'Source'.

    Returns:
        The source component ID, or None if no source component found.

    Raises:
        ValueError: If multiple source components are found, or a component or its config is not an object.
    """
    seen_source = False
    source_id = None
    for position, component in enumerate(pipeline.get('components', []), start=1):
        config = component_config(component, position)
        if config.get('mode', '') == 'Source':
            if seen_source:
                raise MultipleSourcesError('Pipeline has multiple source components, please specify one explicitly')
            seen_source = True
            source_id = component.get('id', None)
    return source_id


def substituted_env(pipeline: Dict[str, Any], env: Dict[str, str]) -> Dict[str, str]:
    """Map each ``${NAME}`` that :func:`resolve_pipeline_env` fills in ``pipeline`` to its value."""
    found = {}
    for name in PLACEHOLDER.findall(json.dumps(pipeline)):
        reference = '${' + name + '}'
        if name.startswith(ALLOWED_ENV_PREFIX) and env.get(name, reference) != reference:
            found[name] = env[name]
    return found
