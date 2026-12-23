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
The settings a connection type may narrow, read from the services that use it.

A node's ``services.json`` names, in its ``credentials`` block, the settings
of its own that a connection may narrow (``"scopes": [{"field": "model"}]``).
How the setting is declared decides its kind:

- ``choice``: an enum (either form), a selector, or an array whose item is an
  enum. A connection holds ``"*"`` or a list of the choices' values. A
  selector's branch that takes a typed value (a required free-text field in
  its properties, :func:`typed_field`) is no choice: the node uses what is
  typed there, which only ``"*"`` allows.
- ``number``: a number or integer with both ``minimum`` and ``maximum``. A
  connection holds a range inside it.
- ``text``: anything else (text, an array of text). A connection holds a list
  of values; one holding ``*``, ``?``, ``[`` or ``]`` is a pattern, and
  ``["*"]`` allows every value.

A type holds scopes when some service of that type declares a scoped
setting. Where several services of one type scope one setting (an OpenAI key
serves chat, embedding and vision nodes), the setting's choices are the union
of theirs, each tagged with the service it comes from (:func:`scope_settings`).

The connection commands check a map against these (:func:`scopes_problem`),
start a new connection from them (:func:`starting_scopes`) and describe them
in ``types`` (:func:`described`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from rocketlib.config import _index_schema

from ai.common.scopes import (
    ALL,
    is_scope_pattern,
    map_problem,
    scope_pattern_problem,
    text_value_ok,
    value_refusal,
)

#: The kinds a scoped setting is of.
CHOICE = 'choice'
NUMBER = 'number'
TEXT = 'text'


@dataclass(frozen=True)
class ScopeChoice:
    """
    One choice of a ``choice`` setting, as one service declares it.

    Attributes:
        value: The choice's value, as text.
        title: Its title for people; its value when it has none.
        service: The service that declares it.
        service_title: That service's title.
        deprecated: The service marks the choice ``"deprecated": true``.
        service_kind: What kind of node that service is: the first word of its
            catalog ``classType`` (``llm``, ``image``, ``embedding``); empty when
            it names none.
    """

    value: str
    title: str
    service: str = ''
    service_title: str = ''
    deprecated: bool = False
    service_kind: str = ''


@dataclass(frozen=True)
class ScopeSetting:
    """
    One setting a connection of a type may narrow.

    Attributes:
        field: The setting's name, the key of a connection's map.
        kind: :data:`CHOICE`, :data:`NUMBER` or :data:`TEXT`.
        title: Its title for people.
        choices: For a choice, every choice the type's services declare.
        min: For a number, the lowest value the services declare.
        max: For a number, the highest.
        segment: For text, some service declares the value one URL path segment
            (``"segment": true``), so a value holds no ``/``.
        typed: For a choice, some service's selector has a branch that takes a
            typed value (:func:`typed_field`): that branch is no choice, and only
            ``"*"`` allows what is typed there.
    """

    field: str
    kind: str
    title: str
    choices: Tuple[ScopeChoice, ...] = ()
    min: Optional[float] = None
    max: Optional[float] = None
    segment: bool = False
    typed: bool = False


def _leaf(field: str, schema: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The descriptor of the first leaf of that short name in a resolved schema, or None."""
    try:
        index = _index_schema(dict(schema))
    except Exception:
        return None
    for leaf in index.leaves.values():
        if leaf.name == field:
            return leaf.descriptor
    return None


def _number(value: Any) -> bool:
    """Whether a value is a number: an int or a float, never a boolean."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _value_text(value: Any) -> str:
    """A choice's value as text: a boolean as ``true``/``false``, anything else as written."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


def _choices(enum: Any, service: str, service_title: str, service_kind: str = '') -> Tuple[ScopeChoice, ...]:
    """
    The choices of an enum in any of its forms, each tagged with its service.

    A selector's object form keys each branch by its value (``{"title", "deprecated"?}``);
    a list holds values, ``[value, title]`` pairs, or objects ``{"value", "title"?, "deprecated"?}``.

    Args:
        enum: The leaf's ``enum``.
        service: The service that declares it.
        service_title: That service's title.
        service_kind: What kind of node that service is (:attr:`ScopeChoice.service_kind`).

    Returns:
        The choices, in the order declared.
    """
    found: List[ScopeChoice] = []

    def add(value: Any, title: Any, deprecated: Any) -> None:
        text = _value_text(value)
        found.append(
            ScopeChoice(
                value=text,
                title=title if isinstance(title, str) and title else text,
                service=service,
                service_title=service_title,
                deprecated=deprecated is True,
                service_kind=service_kind,
            )
        )

    if isinstance(enum, Mapping):
        for value, branch in enum.items():
            branch = branch if isinstance(branch, Mapping) else {}
            add(value, branch.get('title'), branch.get('deprecated'))
    elif isinstance(enum, (list, tuple)):
        for entry in enum:
            if isinstance(entry, Mapping) and 'value' in entry:
                add(entry['value'], entry.get('title'), entry.get('deprecated'))
            elif isinstance(entry, (list, tuple)) and entry:
                extra = next((part for part in entry[2:] if isinstance(part, Mapping)), {})
                add(entry[0], entry[1] if len(entry) > 1 else None, extra.get('deprecated'))
            elif entry is not None:
                add(entry, None, None)
    return tuple(found)


def _branch_field(branch: Any) -> Optional[str]:
    """
    The short name of the field a selector branch takes its value from, or None for a branch that takes none.

    A branch takes a typed value when its properties hold a required text field
    with no choices of its own: the node uses what is typed there in place of
    the branch's value (a model selector's branch for an id its list does not hold).

    Args:
        branch: One branch of a selector's ``enum``, as the engine resolves it.

    Returns:
        The field's short name, or None.
    """
    properties = branch.get('properties') if isinstance(branch, Mapping) else None
    for prop in properties if isinstance(properties, (list, tuple)) else ():
        if (
            isinstance(prop, Mapping)
            and prop.get('type') == 'string'
            and prop.get('required') is True
            and not prop.get('enum')
            and isinstance(prop.get('name'), str)
            and prop['name']
        ):
            return prop['name']
    return None


def typed_field(field: str, schema: Optional[Mapping[str, Any]], value: Any) -> Optional[str]:
    """
    The field whose typed text a node uses for a scoped setting that holds ``value``, or None.

    Args:
        field: The setting's short name.
        schema: The node's resolved schema; None reads no selector.
        value: The value the node holds for the setting.

    Returns:
        The short name of the free-text field of the selector branch ``value``
        names, when that branch takes a typed value (:func:`_branch_field`);
        None for any other value or setting.
    """
    if not isinstance(value, str) or not isinstance(schema, Mapping):
        return None
    enum = (_leaf(field, schema) or {}).get('enum')
    return _branch_field(enum.get(value)) if isinstance(enum, Mapping) else None


def setting_of(
    field: str,
    schema: Optional[Mapping[str, Any]],
    service: str = '',
    service_title: str = '',
    *,
    segment: bool = False,
    service_kind: str = '',
) -> ScopeSetting:
    """
    What kind of setting one scoped field is, read from how the node's resolved schema declares it.

    Args:
        field: The setting's short name.
        schema: The node's resolved schema (``properties`` and ``params``); None reads as text.
        service: The node's provider, which each choice is tagged with.
        service_title: The node's title.
        segment: The service declares the value one URL path segment.
        service_kind: What kind of node the service is, which each choice is tagged with.

    Returns:
        The setting: a choice (an enum, a selector, an array of enum), a
        number (with both ``minimum`` and ``maximum``), or text. A selector's
        branch that takes a typed value (:func:`_branch_field`) is no choice;
        the setting is marked ``typed`` instead.
    """
    descriptor = _leaf(field, schema) if isinstance(schema, Mapping) else None
    descriptor = descriptor or {}
    title = descriptor.get('title') if isinstance(descriptor.get('title'), str) and descriptor.get('title') else field
    enum = descriptor.get('enum')
    item = descriptor.get('item') if isinstance(descriptor.get('item'), Mapping) else None
    if enum is None and descriptor.get('type') == 'array' and item is not None:
        enum = item.get('enum')
    if isinstance(enum, Mapping) and enum:
        listed = {value: branch for value, branch in enum.items() if _branch_field(branch) is None}
        typed = len(listed) < len(enum)
        return ScopeSetting(field, CHOICE, title, _choices(listed, service, service_title, service_kind), typed=typed)
    if isinstance(enum, (list, tuple)) and enum:
        return ScopeSetting(field, CHOICE, title, _choices(enum, service, service_title, service_kind))
    low, high = descriptor.get('minimum'), descriptor.get('maximum')
    if descriptor.get('type') in ('number', 'integer') and _number(low) and _number(high):
        return ScopeSetting(field, NUMBER, title, min=low, max=high)
    return ScopeSetting(field, TEXT, title, segment=segment)


def merged(settings: Iterable[ScopeSetting]) -> List[ScopeSetting]:
    """
    Settings of one type that several services declare, one per field: the choices joined, the ranges widened.

    The first service to declare a field decides its kind and title; a
    choice is listed once per service that declares it, and the setting is
    typed when any service's selector takes a typed value; a text setting is
    one path segment when any service says so.

    Args:
        settings: Each service's settings, in the order the services are read.

    Returns:
        One setting per field, in the order the fields are first met.
    """
    by_field: Dict[str, ScopeSetting] = {}
    for setting in settings:
        held = by_field.get(setting.field)
        if held is None:
            by_field[setting.field] = setting
            continue
        if held.kind != setting.kind:
            continue
        if held.kind == TEXT and setting.segment and not held.segment:
            by_field[setting.field] = ScopeSetting(held.field, held.kind, held.title, segment=True)
        elif held.kind == CHOICE:
            seen = {(choice.value, choice.service) for choice in held.choices}
            extra = tuple(choice for choice in setting.choices if (choice.value, choice.service) not in seen)
            by_field[setting.field] = ScopeSetting(
                held.field, held.kind, held.title, held.choices + extra, typed=held.typed or setting.typed
            )
        elif held.kind == NUMBER:
            low = min(held.min, setting.min) if held.min is not None and setting.min is not None else held.min
            high = max(held.max, setting.max) if held.max is not None and setting.max is not None else held.max
            by_field[setting.field] = ScopeSetting(held.field, held.kind, held.title, min=low, max=high)
    return list(by_field.values())


def entry_settings(provider: str, entry: Mapping[str, Any]) -> Tuple[Optional[str], List[ScopeSetting]]:
    """
    The type one service's full entry names, and the settings it scopes.

    Args:
        provider: The service's provider.
        entry: Its full entry, as the service catalog answers it
            (``properties`` resolved, ``credentials`` with its ``type`` and ``scopes`` as authored).

    Returns:
        ``(type, settings)``; ``(None, [])`` for an entry with no credentials block.
        A setting is titled by its scope's ``title`` when the scope declares one
        (one type serving several products: ``Gmail access``), else by the
        setting's own title.
    """
    block = entry.get('credentials') if isinstance(entry, Mapping) else None
    if not isinstance(block, Mapping) or not isinstance(block.get('type'), str):
        return None, []
    title = entry.get('title') if isinstance(entry.get('title'), str) else provider
    # What kind of node the service is: the first word of its catalog class
    classes = entry.get('classType')
    kind = next((word for word in classes if isinstance(word, str) and word), '') if isinstance(classes, list) else ''
    settings = []
    for declared in block.get('scopes') or []:
        if isinstance(declared, Mapping) and isinstance(declared.get('field'), str) and declared['field']:
            segment = declared.get('segment') is True
            setting = setting_of(declared['field'], entry, provider, title, segment=segment, service_kind=kind)
            # The scope's own title, when it declares one, names the setting on the connection screen
            named = declared.get('title')
            if isinstance(named, str) and named.strip():
                setting = replace(setting, title=named.strip())
            settings.append(setting)
    return block['type'], settings


async def scope_settings(account_info: Any) -> Dict[str, List[ScopeSetting]]:
    """
    The settings each connection type may narrow, from every service the caller is served.

    Args:
        account_info: The caller, or None for no caller (the platform's public nodes).

    Returns:
        Type -> its settings (:func:`merged`); a type no service scopes is absent.
    """
    # Imported here: the catalog reads the engine and the rail, which a test replaces on the module
    from . import services_catalog

    summary = await services_catalog.get_summary(account_info)
    found: Dict[str, List[ScopeSetting]] = {}
    for provider in sorted((summary or {}).get('services') or {}):
        brief = summary['services'][provider]
        block = brief.get('credentials') if isinstance(brief, Mapping) else None
        if not isinstance(block, Mapping) or not block.get('scopes'):
            continue
        entry = await services_catalog.get_service(provider, account_info)
        kind, settings = entry_settings(provider, entry or {})
        if kind is not None and settings:
            found.setdefault(kind, []).extend(settings)
    return {kind: merged(settings) for kind, settings in found.items()}


def described(settings: Iterable[ScopeSetting]) -> List[Dict[str, Any]]:
    """
    The settings as the ``types`` answer gives them.

    Args:
        settings: One type's settings.

    Returns:
        ``[{field, kind, title, choices?: [{value, title, service, serviceTitle, serviceKind?, deprecated?}], typed?,
        min?, max?, segment?}]``. ``serviceKind`` is the first word of the
        service's catalog ``classType``, absent when it names none. ``typed`` is true on a choice some service's selector also
        takes a typed value for, which only ``"*"`` allows; ``segment`` is true
        on a text setting some service declares one URL path segment. Each is
        absent otherwise.
    """
    answer = []
    for setting in settings:
        entry: Dict[str, Any] = {'field': setting.field, 'kind': setting.kind, 'title': setting.title}
        if setting.segment:
            entry['segment'] = True
        if setting.kind == CHOICE:
            entry['choices'] = []
            for choice in setting.choices:
                shown: Dict[str, Any] = {
                    'value': choice.value,
                    'title': choice.title,
                    'service': choice.service,
                    'serviceTitle': choice.service_title,
                }
                if choice.service_kind:
                    shown['serviceKind'] = choice.service_kind
                if choice.deprecated:
                    shown['deprecated'] = True
                entry['choices'].append(shown)
            if setting.typed:
                entry['typed'] = True
        if setting.kind == NUMBER:
            entry['min'], entry['max'] = setting.min, setting.max
        answer.append(entry)
    return answer


def starting_scopes(settings: Iterable[ScopeSetting]) -> Dict[str, Any]:
    """
    What a new connection allows before its owner says otherwise: everything, for every setting.

    Every choice for a choice setting (``"*"``), the whole declared range for
    a number, and every value for a text one (``["*"]``: a pattern that
    admits every value the setting's text rule keeps, so on a setting
    declared one URL path segment every name without ``/``).

    Args:
        settings: The type's settings.

    Returns:
        The map.
    """
    scopes: Dict[str, Any] = {}
    for setting in settings:
        if setting.kind == CHOICE:
            scopes[setting.field] = ALL
        elif setting.kind == NUMBER:
            scopes[setting.field] = {'min': setting.min, 'max': setting.max}
        else:
            scopes[setting.field] = [ALL]
    return scopes


def without_unknown(
    scopes: Mapping[str, Any], settings: Iterable[ScopeSetting], stored: Mapping[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """
    A map an edit sends, less the entries the type's services no longer know that the connection already holds.

    A setting no service of the type scopes now, or a choice none declares now, allows nothing a node can ask
    for. An edit that sends one back as the connection holds it is not refused for it: the entry is dropped. A
    setting or a choice the connection does not hold is left for :func:`scopes_problem` to refuse.

    Args:
        scopes: The map the edit sends, already a map (``ai.common.scopes.map_problem``).
        settings: The type's settings (:func:`scope_settings`).
        stored: The map the connection holds.

    Returns:
        ``(map, warnings)``: the map without those entries, and one sentence for each entry dropped.
    """
    by_field = {setting.field: setting for setting in settings}
    kept: Dict[str, Any] = {}
    warnings: List[str] = []
    for field, allowed in scopes.items():
        setting = by_field.get(field)
        held = stored.get(field)
        if setting is None and held is not None:
            warnings.append(
                f'"{field}" is no setting a node of this type narrows now: it was dropped from what the connection allows'
            )
            continue
        if setting is not None and setting.kind == CHOICE and isinstance(allowed, (list, tuple)):
            known = {choice.value for choice in setting.choices}
            gone = [
                value for value in allowed if value not in known and isinstance(held, (list, tuple)) and value in held
            ]
            warnings.extend(
                f'"{value}" is no choice of {setting.title} now: it was dropped from what the connection allows'
                for value in gone
            )
            allowed = [value for value in allowed if value not in gone]
        kept[field] = allowed
    return kept, warnings


def scopes_problem(kind: str, scopes: Any, settings: Iterable[ScopeSetting]) -> Optional[Tuple[str, str]]:
    """
    Why a map cannot be saved on a connection of a type, naming the setting; None when it can.

    The shape and limits every keyring checks (``ai.common.scopes.map_problem``),
    then each setting against how the type's services declare it: a setting
    no service of the type scopes is refused; a choice holds ``"*"`` or values
    among the choices the services declare (so a value may hold ``/``; a
    branch that takes a typed value is none of them); a text
    setting holds a list of values, each kept by the text rule (no ``\\``,
    ``%``, control character, ``.`` or ``..``, and no ``/`` where a service
    declares the setting one path segment) or a well-formed pattern; a
    number holds a range within the declared one.

    Args:
        kind: The connection's type.
        scopes: The map.
        settings: The type's settings (:func:`scope_settings`).

    Returns:
        ``(field, message)``: the argument path (``scopes`` or ``scopes.<setting>``) and why; None.
    """
    problem = map_problem(scopes)
    if problem is not None:
        return 'scopes', problem
    by_field = {setting.field: setting for setting in settings}
    for field, allowed in scopes.items():
        where = f'scopes.{field}'
        setting = by_field.get(field)
        if setting is None:
            return where, f'no {kind} node lets a connection narrow "{field}"'
        if setting.kind == CHOICE:
            if isinstance(allowed, Mapping):
                return where, f'{setting.title} is a choice: a connection allows "*" or a list of its choices'
            if allowed == ALL:
                continue
            known = {choice.value for choice in setting.choices}
            for value in allowed:
                if value not in known:
                    return where, f'"{value}" is no choice of {setting.title}'
        elif setting.kind == NUMBER:
            if not isinstance(allowed, Mapping):
                return where, f'{setting.title} is a number: a connection allows a range {{"min": n, "max": m}}'
            low, high = setting.min, setting.max
            if (low is not None and allowed['min'] < low) or (high is not None and allowed['max'] > high):
                return where, f'{setting.title} runs from {low} to {high}: a connection allows a range within it'
        else:
            if not isinstance(allowed, (list, tuple)):
                return where, f'{setting.title} is text: a connection allows a list of values'
            for value in allowed:
                if not text_value_ok(value, segment=setting.segment):
                    return where, value_refusal(where, segment=setting.segment)
                reason = scope_pattern_problem(value) if is_scope_pattern(value) else None
                if reason is not None:
                    return where, f'{where} holds a pattern that is not one: {reason}'
    return None
