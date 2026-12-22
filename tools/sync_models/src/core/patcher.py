"""
Patcher — reads and writes the ``model`` selector of a services file in the B6 node format.

A B6 node lists its models as the branches of its ``model`` selector: an
object-form ``enum`` keyed by model id, each branch a title and the
constants it pins::

    "models/gemini-3.1-pro-preview": {
        "title": "Gemini 3.1 Pro",
        "properties": [
            { "name": "modelTotalTokens", "type": "constant", "default": 1048576 },
            { "name": "modelOutputTokens", "type": "constant", "default": 65536 }
        ]
    },

The selector sits in ``properties`` (or in ``propertyDefinitions`` when
``properties`` names it). A string in a branch is a reference to a property,
not a constant. The ``custom`` branch takes a model id the catalogue does not
list; it is never read as a model and never touched.

Reading
-------
Each branch but ``custom`` becomes one profile, keyed by its model id, in the
shape the merger works on: ``title``, ``model`` (the branch key),
``modelTotalTokens`` / ``modelOutputTokens`` when pinned,
``capabilities.reasoning`` when a ``reasoning`` constant is pinned, and
``deprecated`` when the branch carries ``"deprecated": true`` beside its
title. A branch records nothing about where it came from, so every
profile reads as ``modelSource: manual``: the provider's own API has authority
over it, a fallback source (OpenRouter, LiteLLM) has none.

Writing
-------
``patch()`` is the only way this tool writes a services file. It edits the
text in place: a constant's value, a branch's ``deprecated`` flag (on its own
line after the title, or beside the title on a one-line branch), an inserted
constant, an inserted branch. Every other byte (comments, formatting,
the other members) is left as it was, and the result is checked to differ
from the original only inside the selector. A write never deletes a branch
and never touches ``custom``. A branch is written from the selector's
constants only (``modelTotalTokens``, ``modelOutputTokens``, ``reasoning``),
and only of a kind some model branch of the node pins already, so no other
profile field (``apikey``, ``base_url``, ``serverbase``) can reach a branch
and no constant kind is introduced on a node that carries none of it.

Formats refused
---------------
A file with no ``model`` selector of that shape is refused (``FormatError``),
read or written. So is a pre-B6 file (``preconfig.profiles`` and a ``fields``
block): every node this tool syncs is in the B6 format.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple

from core import jsonc
from core.merger import _make_profile_key

try:
    import json5
except ImportError:
    raise ImportError("The 'json5' package is required. Install it with: pip install json5")


#: The property whose branches are the node's models
SELECTOR = 'model'

#: The branch that takes a model id the catalogue does not list; never read or written
CUSTOM_BRANCH = 'custom'

#: The branch member that marks a retired model
DEPRECATED_FLAG = 'deprecated'

#: The constants a sync writes into a branch, in the order a branch lists them
MODEL_CONSTANTS = ('modelTotalTokens', 'modelOutputTokens', 'reasoning')

#: Constants that are token limits, read and written as the profile field of the same name
_TOKEN_CONSTANTS = ('modelTotalTokens', 'modelOutputTokens')

#: A limit that would move by more than this factor, either way, is held for a human
LIMIT_FACTOR = 10

#: An output limit that would grow by more than this factor is held for a human
OUTPUT_GROWTH_FACTOR = 2

#: How a held change names each limit
_LIMIT_LABELS = {'modelTotalTokens': 'context window', 'modelOutputTokens': 'output limit'}


class FormatError(ValueError):
    """A services file this tool does not read or write: refused, and left untouched."""


def load(file_path: str) -> Dict[str, Any]:
    """
    Parse a services file (JSONC) and return its data as a dict.

    Args:
        file_path: Path to the services file

    Returns:
        Parsed data dict
    """
    with open(file_path, 'r', encoding='utf-8') as fh:
        return json5.load(fh)


def _read_text(file_path: str) -> str:
    """Read a file's text exactly, line endings included."""
    with open(file_path, 'r', encoding='utf-8', newline='') as fh:
        return fh.read()


def _leaf(entry: jsonc.Node) -> Optional[str]:
    """
    Name the leaf a branch entry supplies, or None for a model constant the sync writes.

    A string entry references a property (``llm_example.serverbase``); an
    object is a constant or an inline property (``{"base": "llm.local.serverbase"}``).

    Args:
        entry: One entry of a branch's ``properties``

    Returns:
        The leaf's short name, or None for a model constant
    """
    if entry.kind == 'scalar':
        return str(entry.value).rsplit('.', 1)[-1]
    if entry.kind != 'object':
        return None
    name = entry.get('name')
    kind = entry.get('type')
    if name is not None and name.value in MODEL_CONSTANTS and kind is not None and kind.value == 'constant':
        return None
    if name is not None:
        return str(name.value)
    base = entry.get('base')
    return str(base.value).rsplit('.', 1)[-1] if base is not None else None


def _constant_entries(branch: jsonc.Node) -> Dict[str, jsonc.Node]:
    """
    Return a branch's constants by name.

    Args:
        branch: A branch object

    Returns:
        name -> the constant's object node
    """
    found: Dict[str, jsonc.Node] = {}
    entries = branch.get('properties')
    for entry in entries.items if entries is not None and entries.kind == 'array' else []:
        if entry.kind != 'object':
            continue
        name, kind = entry.get('name'), entry.get('type')
        if name is not None and kind is not None and kind.value == 'constant' and entry.get('default') is not None:
            found[str(name.value)] = entry
    return found


def _flagged(branch: jsonc.Node) -> bool:
    """Tell whether a branch carries ``"deprecated": true``."""
    flag = branch.get(DEPRECATED_FLAG)
    return flag is not None and flag.value is True


def _constant_text(name: str, value: Any) -> str:
    """Render one constant the way the services files write it."""
    return f'{{ "name": {json.dumps(name)}, "type": "constant", "default": {json.dumps(value)} }}'


def _profile_constants(profile: Dict[str, Any], names: Iterable[str]) -> Dict[str, Any]:
    """
    Return the constants a profile pins, limited to ``names``.

    ``reasoning`` is written only when the model reasons: a branch never
    carries ``reasoning: false``.

    Args:
        profile: A profile in the merger's shape
        names: The constants the node's branches carry

    Returns:
        name -> value, in ``MODEL_CONSTANTS`` order
    """
    out: Dict[str, Any] = {}
    for name in MODEL_CONSTANTS:
        if name not in names:
            continue
        if name == 'reasoning':
            if bool((profile.get('capabilities') or {}).get('reasoning')):
                out[name] = True
        elif isinstance(profile.get(name), int) and not isinstance(profile.get(name), bool):
            out[name] = profile[name]
    return out


def held_limits(current: Dict[str, Any], wanted: Dict[str, Any], new_branch: bool = False) -> Dict[str, str]:
    """
    Name the token-limit changes a sync holds for a human instead of writing.

    Sources get limits wrong (an output limit reported as the window, a window
    in the wrong unit), and a wrong limit breaks every call to the model. A
    change is held when:

    - the limit supplied is not a positive whole number (a new branch's too);
    - the limit has no baseline (the branch holds none, or 0): nothing says the
      new value is plausible;
    - the context window would grow more than ``LIMIT_FACTOR`` times, or either
      limit would shrink below ``1 / LIMIT_FACTOR`` of its current value;
    - the output limit would grow more than ``OUTPUT_GROWTH_FACTOR`` times;
    - the RESULTING pair (each limit as written, or as it stands when its change
      is not written) would have the output above the window. Then every change
      not yet held is held too, so the branch keeps a consistent pair: a lowered
      window under an unchanged output is held, and so is a lowered window under
      an output that is held itself.

    A new branch has no current values: only the first and the last rule apply to it.

    Args:
        current: The branch's limits as the file holds them (empty for a new branch)
        wanted: The limits the sync would write
        new_branch: True for a branch the file does not have yet

    Returns:
        field -> why it is held, each reason naming its own rule
    """
    changed = {
        name: wanted[name]
        for name in _TOKEN_CONSTANTS
        if wanted.get(name) is not None and wanted[name] != current.get(name)
    }
    held: Dict[str, str] = {}
    for name, new in changed.items():
        label = _LIMIT_LABELS[name]
        if not isinstance(new, int) or isinstance(new, bool) or new <= 0:
            held[name] = f'the {label} {new!r} is not a positive number'
            continue
        if new_branch:
            continue
        old = current.get(name)
        if not isinstance(old, int) or isinstance(old, bool) or old <= 0:
            held[name] = f'the branch holds no {label} to compare {new:,} with'
            continue
        growth = OUTPUT_GROWTH_FACTOR if name == 'modelOutputTokens' else LIMIT_FACTOR
        if new > old * growth:
            held[name] = f'the {label} would grow more than {growth}x ({old:,} → {new:,})'
        elif new * LIMIT_FACTOR < old:
            held[name] = f'the {label} would shrink below a tenth ({old:,} → {new:,})'

    # The pair as the file would hold it after the write
    result = {
        name: changed[name] if name in changed and name not in held else current.get(name) for name in _TOKEN_CONSTANTS
    }
    total, output = result['modelTotalTokens'], result['modelOutputTokens']
    if isinstance(total, int) and isinstance(output, int) and output > total:
        for name in changed:
            held.setdefault(name, f'the output limit {output:,} would exceed the context window {total:,}')
    return held


class ModelSelector:
    """
    The ``model`` selector of one B6 services file: its models as profiles, and the write.

    Attributes:
        path: The services file
        text: Its text as read
        constants: The model constants the sync may write, in ``MODEL_CONSTANTS`` order:
            only the kinds at least one of the node's model branches pins already. A
            sync never adds a constant kind the node carries nowhere (``reasoning`` on
            Gemini, whose branches pin none), on an existing branch or a new one
        held_leaves: Leaves every model branch supplies besides the model constants
            (``serverbase`` on a node whose driver needs a per-model endpoint). The sync
            writes none of them, so it adds no model to such a node: a branch without
            them would not start
    """

    def __init__(self, path: str, text: str):
        """
        Args:
            path: The services file, for messages
            text: Its text

        Raises:
            FormatError: The file has no B6 ``model`` selector, or is in the pre-B6 format
        """
        self.path = path
        self.text = text
        try:
            data = json5.loads(text)
            root = jsonc.parse(text)
        except ValueError as error:
            raise FormatError(f'sync_models cannot read {path}: {error}') from error
        if not isinstance(data, dict) or root.kind != 'object':
            raise FormatError(f'sync_models cannot read {path}: it is not a services definition')
        self._data = data
        located = self._locate(root)
        if 'preconfig' in data:
            raise FormatError(
                f'sync_models does not write {path}: it has "preconfig", the pre-B6 node format, which this '
                'tool no longer reads or writes (R271). Every node it syncs lists its models as the branches '
                'of its "model" selector; convert the node to that format'
            )
        if located is None:
            raise FormatError(
                f'sync_models cannot sync {path}: it has no "model" selector with object-form branches '
                '(the B6 node format) and no "preconfig", so it lists no models this tool can read'
            )
        self._enum, self._enum_path = located
        #: Where the branches sit in the text: (start, end) of the selector's ``enum`` object
        self.span: Tuple[int, int] = (self._enum.start, self._enum.end)
        self.branches: Dict[str, jsonc.Node] = {}
        for key, _start, value in self._enum.members:
            if value.kind != 'object':
                raise FormatError(f'sync_models cannot read {path}: branch {key!r} of "model" is not an object')
            self.branches[key] = value

        # A sync never adds a constant kind none of the node's model branches carries
        models = [node for key, node in self.branches.items() if key != CUSTOM_BRANCH]
        pinned = {name for node in models for name in _constant_entries(node)}
        self.constants: Tuple[str, ...] = tuple(name for name in MODEL_CONSTANTS if name in pinned)
        leaves = [self._leaves(node) for node in models]
        self.held_leaves: Tuple[str, ...] = tuple(sorted(set.intersection(*leaves))) if leaves else ()

    # ---- reading --------------------------------------------------------------

    @staticmethod
    def _locate(root: jsonc.Node) -> Optional[Tuple[jsonc.Node, Tuple[Any, ...]]]:
        """
        Find the ``model`` selector's ``enum``: (its node, its path in the data), or None.

        Args:
            root: The document's root object

        Returns:
            The enum object and the data path to it, or None when there is none
        """
        properties = root.get('properties')
        if properties is None or properties.kind != 'array':
            return None
        for index, entry in enumerate(properties.items):
            if entry.kind == 'object':
                name = entry.get('name')
                if name is None or name.value != SELECTOR:
                    continue
                selector, path = entry, ('properties', index)
            elif entry.kind == 'scalar' and entry.value == SELECTOR:
                definitions = root.get('propertyDefinitions')
                selector = definitions.get(SELECTOR) if definitions is not None else None
                if selector is None:
                    continue
                path = ('propertyDefinitions', SELECTOR)
            else:
                continue
            enum = selector.get('enum') if selector.kind == 'object' else None
            if enum is not None and enum.kind == 'object':
                return enum, (*path, 'enum')
        return None

    @staticmethod
    def _leaves(branch: jsonc.Node) -> set:
        """Return the leaves a branch supplies besides the model constants."""
        entries = branch.get('properties')
        items = entries.items if entries is not None and entries.kind == 'array' else []
        return {leaf for leaf in (_leaf(entry) for entry in items) if leaf}

    def profiles(self) -> Dict[str, Dict[str, Any]]:
        """
        Return every model branch as a profile in the merger's shape, keyed by model id.

        Returns:
            model id -> profile; ``custom`` is not a model and is left out
        """
        out: Dict[str, Dict[str, Any]] = {}
        for key, node in self.branches.items():
            if key == CUSTOM_BRANCH:
                continue
            title_node = node.get('title')
            profile: Dict[str, Any] = {
                'title': str(title_node.value) if title_node is not None else key,
                'model': key,
                'modelSource': 'manual',
            }
            constants = {name: entry.get('default').value for name, entry in _constant_entries(node).items()}
            for name in _TOKEN_CONSTANTS:
                if name in constants:
                    profile[name] = constants[name]
            if 'reasoning' in constants:
                profile['capabilities'] = {'reasoning': bool(constants['reasoning'])}
            if _flagged(node):
                profile['deprecated'] = True
            out[key] = profile
        return out

    def look_alike(self, model_id: str) -> Optional[str]:
        """
        Name the branch a model id differs from only in case or punctuation, or None.

        ``grok-4.1-fast-reasoning`` and ``grok-4-1-fast-reasoning`` derive to one key
        (``merger._make_profile_key``). They may be one model under two spellings or
        two models, and nothing in the file says which, so the sync neither merges
        such an id into the branch nor adds it beside it: it holds it for a human.
        A provider's declared alias (``normalize_profile_model_id``) is matched
        before this and never reaches it.

        Args:
            model_id: An id the selector has no branch for

        Returns:
            The existing branch's id, or None
        """
        derived = _make_profile_key(model_id)
        for key in self.branches:
            if key not in (model_id, CUSTOM_BRANCH) and _make_profile_key(key) == derived:
                return key
        return None

    def records(self, field: str) -> bool:
        """
        Tell whether a change to a profile field is written into the branch.

        A branch records its token limits and reasoning (where the node carries
        them) and the deprecated flag. Nothing else of a profile has a place in it:
        ``modelSource``, ``deprecatedBy`` and ``migration`` are not written.

        Args:
            field: A field name as the merger reports it (``capabilities.reasoning`` for reasoning)

        Returns:
            True when a change to it reaches the file
        """
        if field == 'deprecated':
            return True
        if field == 'capabilities.reasoning':
            return 'reasoning' in self.constants
        return field in _TOKEN_CONSTANTS and field in self.constants

    # ---- writing --------------------------------------------------------------

    def _newline(self) -> str:
        """Return the file's line ending: CRLF, LF, or a bare CR."""
        if '\r\n' in self.text:
            return '\r\n'
        if '\n' not in self.text and '\r' in self.text:
            return '\r'
        return '\n'

    def _deprecation_edits(
        self, key: str, branch: jsonc.Node, profile: Dict[str, Any], protected: bool
    ) -> List[Tuple[int, int, str]]:
        """
        The edits that set a branch's ``deprecated`` flag as its profile says.

        A protected branch keeps what it has.

        Args:
            key: The branch's model id, for messages
            branch: The branch object
            profile: Its profile, in the merger's shape
            protected: True when the branch's mark is never changed

        Returns:
            The edits; empty when the branch is as its profile says

        Raises:
            FormatError: The branch must be flagged and has no title to place the flag after
        """
        title_node = branch.get('title')
        flagged = _flagged(branch)
        wanted = flagged if protected else bool(profile.get('deprecated'))
        edits: List[Tuple[int, int, str]] = []
        if wanted and not flagged:
            flag = branch.get(DEPRECATED_FLAG)
            if flag is not None:
                edits.append((flag.start, flag.end, 'true'))
            elif title_node is None:
                raise FormatError(f'sync_models cannot flag branch {key!r} of {self.path}: it has no title')
            else:
                edits.extend(self._flag_insertion(branch, title_node))
        elif flagged and not wanted:
            edits.append(self._flag_removal(branch))
        return edits

    def _flag_insertion(self, branch: jsonc.Node, title_node: jsonc.Node) -> List[Tuple[int, int, str]]:
        """
        The edits that add ``"deprecated": true`` after a branch's title.

        On its own line, at the title's indent, when the title starts its line and
        ends it (a comment on the title's line stays there); beside the title otherwise.

        Args:
            branch: The branch object
            title_node: Its title's value

        Returns:
            The edits
        """
        member = f'"{DEPRECATED_FLAG}": true'
        indent = jsonc.line_indent(self.text, branch.key_start('title'))
        if indent is not None:
            try:
                line_end, comma = self._line_end_after(title_node.end)
            except FormatError:
                line_end, comma = None, False
            if line_end is not None:
                line = f'{self._newline()}{indent}{member}'
                if comma:
                    return [(line_end, line_end, line + ',')]
                return [(title_node.end, title_node.end, ','), (line_end, line_end, line)]
        return [(title_node.end, title_node.end, f', {member}')]

    def _flag_removal(self, branch: jsonc.Node) -> Tuple[int, int, str]:
        """
        The edit that removes a branch's ``deprecated`` member.

        A member on a line of its own goes with its line; one beside other members
        goes with the separator before it (or after it, when it comes first).

        Args:
            branch: The branch object, which carries the member

        Returns:
            The edit
        """
        index = max(i for i, (name, _start, _value) in enumerate(branch.members) if name == DEPRECATED_FLAG)
        _name, start, flag = branch.members[index]
        text = self.text
        indent = jsonc.line_indent(text, start)
        if indent is not None:
            try:
                line_end, comma = self._line_end_after(flag.end)
            except FormatError:
                line_end, comma = None, False
            if line_end is not None and comma:
                width = 2 if text.startswith('\r\n', line_end) else 1 if line_end < len(text) else 0
                return start - len(indent), line_end + width, ''
        if index > 0:
            return branch.members[index - 1][2].end, flag.end, ''
        if index + 1 < len(branch.members):
            return start, branch.members[index + 1][1], ''
        end = flag.end
        while end < len(text) and text[end] in ' \t':
            end += 1
        return start, end + 1 if text.startswith(',', end) else flag.end, ''

    def _constant_edits(self, branch: jsonc.Node, wanted: Dict[str, Any]) -> List[Tuple[int, int, str]]:
        """The edits that set a branch's constants to ``wanted``: values replaced, missing ones inserted."""
        edits: List[Tuple[int, int, str]] = []
        current = _constant_entries(branch)
        missing = []
        for name, value in wanted.items():
            entry = current.get(name)
            if entry is None:
                missing.append(name)
                continue
            default = entry.get('default')
            if default.value != value or type(default.value) is not type(value):
                edits.append((default.start, default.end, json.dumps(value)))
        if not missing:
            return edits

        entries = branch.get('properties')
        if entries is None or entries.kind != 'array' or not entries.items:
            raise FormatError(
                f'sync_models cannot add {", ".join(missing)} to a branch of {self.path}: it lists no properties'
            )
        first = entries.items[0]
        indent = jsonc.line_indent(self.text, first.start)
        separator = f',{self._newline()}{indent}' if indent is not None else ', '
        for name in missing:
            # After the last model constant that sorts before it; before the first entry when none does
            order = MODEL_CONSTANTS.index(name)
            anchor = None
            for entry in entries.items:
                entry_name = entry.get('name') if entry.kind == 'object' else None
                if entry_name is not None and entry_name.value in MODEL_CONSTANTS[:order]:
                    anchor = entry
            text = _constant_text(name, wanted[name])
            if anchor is None:
                edits.append((first.start, first.start, text + separator))
            else:
                edits.append((anchor.end, anchor.end, separator + text))
        return edits

    def _render_branch(self, key: str, profile: Dict[str, Any], indent: str, unit: str) -> str:
        """Render a new branch at ``indent``: its title, its deprecated flag and the node's constants, nothing else."""
        title = json.dumps(str(profile.get('title') or key), ensure_ascii=False)
        flag = f'"{DEPRECATED_FLAG}": true' if profile.get('deprecated') else None
        constants = _profile_constants(profile, self.constants)
        head = f'{json.dumps(key, ensure_ascii=False)}: '
        if not constants:
            return head + f'{{ "title": {title}{", " + flag if flag else ""} }}'
        newline = self._newline()
        lines = [
            '{',
            f'{indent}{unit}"title": {title},',
            *([f'{indent}{unit}{flag},'] if flag else []),
            f'{indent}{unit}"properties": [',
            f',{newline}'.join(f'{indent}{unit}{unit}{_constant_text(n, v)}' for n, v in constants.items()),
            f'{indent}{unit}]',
            f'{indent}}}',
        ]
        return head + newline.join(lines)

    def _not_one_per_line(self) -> FormatError:
        """The refusal for a layout the writer cannot insert a branch into."""
        return FormatError(f'sync_models cannot add a model to {self.path}: its branches are not one per line')

    def _line_end_after(self, offset: int) -> Tuple[int, bool]:
        """
        Find where the line of a member's value ends: past its comma and any comment on that line.

        Args:
            offset: Just past the member's value

        Returns:
            (the offset of the line's terminator, or the text's end; whether a comma follows the value)

        Raises:
            FormatError: Another member follows on the same line
        """
        text, pos = self.text, offset
        while pos < len(text) and text[pos] in ' \t':
            pos += 1
        comma = pos < len(text) and text[pos] == ','
        if comma:
            pos += 1
            while pos < len(text) and text[pos] in ' \t':
                pos += 1
        if text.startswith('//', pos):
            terminator = jsonc.TERMINATOR.search(text, pos)
            return (terminator.start() if terminator else len(text)), comma
        if text.startswith('/*', pos):
            close = text.find('*/', pos)
            pos = len(text) if close < 0 else close + 2
            while pos < len(text) and text[pos] in ' \t':
                pos += 1
        if pos < len(text) and not jsonc.TERMINATOR.match(text, pos):
            raise self._not_one_per_line()
        return pos, comma

    def _insertion(self, keys: List[str], profiles: Dict[str, Dict[str, Any]]) -> List[Tuple[int, int, str]]:
        """
        The edits that add new branches, in the given order.

        They go before the selector's first member: a selector lists current models
        newest first, and a new model is the newest. No existing member moves.
        """
        if self.held_leaves:
            raise FormatError(
                f'sync_models cannot add {", ".join(keys)} to {self.path}: every model branch of the node '
                f'supplies {", ".join(self.held_leaves)}, which the sync does not write'
            )
        members = self._enum.members
        if not members:
            raise FormatError(f'sync_models cannot add a model to {self.path}: its "model" selector has no branches')
        newline = self._newline()
        # The layout a model branch of the file takes (a tab per step in every services file)
        models = [(key, start, node) for key, start, node in members if key != CUSTOM_BRANCH]
        _key, style_start, style = (models or members)[-1]
        style_indent = jsonc.line_indent(self.text, style_start)
        title_key = style.key_start('title')
        title_indent = jsonc.line_indent(self.text, title_key) if title_key is not None else None
        if style_indent is not None and title_indent and title_indent.startswith(style_indent):
            unit = title_indent[len(style_indent) :] or '\t'
        else:
            unit = '\t'

        _key, first, _node = members[0]
        indent = jsonc.line_indent(self.text, first)
        if indent is None:
            raise self._not_one_per_line()
        rendered = [self._render_branch(key, profiles[key], indent, unit) for key in keys]
        return [(first, first, ''.join(f'{text},{newline}{indent}' for text in rendered))]

    def current_constants(self, key: str) -> Dict[str, Any]:
        """
        Return the model constants a branch pins in the file, by name.

        Args:
            key: The branch's model id

        Returns:
            name -> value; empty for a branch the selector does not have
        """
        branch = self.branches.get(key)
        if branch is None:
            return {}
        return {name: entry.get('default').value for name, entry in _constant_entries(branch).items()}

    def _refuse_held_limits(self, key: str, current: Dict[str, Any], wanted: Dict[str, Any], new: bool = False) -> None:
        """Refuse a write carrying a limit change ``held_limits`` holds: the backstop for the sync's own hold."""
        held = held_limits(current, wanted, new_branch=new)
        if held:
            reasons = '; '.join(f'{name} {reason}' for name, reason in held.items())
            raise FormatError(f'sync_models holds a limit change of {key!r} in {self.path} for a human: {reasons}')

    def render(self, updated_profiles: Dict[str, Any], protected_profile_keys: Optional[Iterable[str]] = None) -> str:
        """
        Return the file's text with its branches set to ``updated_profiles``.

        A profile whose branch exists sets that branch's constants and
        ``deprecated`` flag; one with no branch becomes a new branch, inserted before the
        selector's first member in sorted model-id order, so a repeated run writes the same
        bytes. A branch absent from ``updated_profiles`` is left as it is: a
        write never deletes one. ``custom`` is never touched, and a protected
        branch's flag is never changed. The merger keeps a branch's flag on its
        profile (a branch records no author for it), so a sync never lifts one.

        Args:
            updated_profiles: model id -> profile, in the merger's shape
            protected_profile_keys: Model ids whose deprecated flag is never changed

        Returns:
            The new text (the original text when nothing changes)

        Raises:
            FormatError: A profile is keyed by something other than its model id, a new
                model would need a leaf the sync does not write, a limit change is one
                ``held_limits`` holds, or the result would change anything outside the
                selector
        """
        protected: FrozenSet[str] = frozenset(protected_profile_keys or ())
        edits: List[Tuple[int, int, str]] = []
        new_keys: List[str] = []
        for key, profile in updated_profiles.items():
            if key == CUSTOM_BRANCH or not isinstance(profile, dict) or not profile.get('model'):
                continue
            if profile['model'] != key:
                raise FormatError(
                    f'sync_models cannot write profile {key!r} to {self.path}: it names model '
                    f'{profile["model"]!r}, and a branch is keyed by its model id'
                )
            branch = self.branches.get(key)
            if branch is None:
                new_keys.append(key)
                continue
            edits.extend(self._deprecation_edits(key, branch, profile, key in protected))
            wanted = _profile_constants(profile, self.constants)
            self._refuse_held_limits(key, self.current_constants(key), wanted)
            edits.extend(self._constant_edits(branch, wanted))
        for key in new_keys:
            existing = self.look_alike(key)
            if existing is not None:
                raise FormatError(
                    f'sync_models holds {key!r} for a human: it is a possible alias of {existing!r} in {self.path}'
                )
            self._refuse_held_limits(key, {}, _profile_constants(updated_profiles[key], self.constants), new=True)
        if new_keys:
            edits.extend(self._insertion(sorted(new_keys), updated_profiles))
        if not edits:
            return self.text

        text = jsonc.apply_edits(self.text, edits)
        self._check_only_the_selector_changed(text)
        return text

    def _check_only_the_selector_changed(self, text: str) -> None:
        """Refuse a result that parses differently anywhere but inside the selector's enum."""

        def without_enum(data: Any) -> Any:
            node = data
            for step in self._enum_path[:-1]:
                node = node[step]
            node.pop(self._enum_path[-1])
            return data

        try:
            after = json5.loads(text)
        except ValueError as error:
            raise FormatError(f'sync_models made {self.path} unreadable: {error}') from error
        if without_enum(after) != without_enum(copy.deepcopy(self._data)):
            raise FormatError(f'sync_models would change {self.path} outside its "model" selector; nothing written')


def read_selector(file_path: str) -> ModelSelector:
    """
    Read the ``model`` selector of a services file.

    Args:
        file_path: Path to the services file

    Returns:
        The selector

    Raises:
        FormatError: The file is not in the B6 node format with a ``model`` selector
    """
    return ModelSelector(file_path, _read_text(file_path))


def get_profiles(file_path: str) -> Dict[str, Dict[str, Any]]:
    """
    Return the models of a services file as profiles in the merger's shape, keyed by model id.

    Args:
        file_path: Path to the services file

    Returns:
        model id -> profile (``custom`` left out)

    Raises:
        FormatError: The file is not in the B6 node format with a ``model`` selector
    """
    return read_selector(file_path).profiles()


def patch(
    file_path: str,
    updated_profiles: Dict[str, Any],
    protected_profile_keys: Optional[Iterable[str]] = None,
    dry_run: bool = False,
) -> str:
    """
    Write ``updated_profiles`` into the ``model`` selector of a services file.

    The single door every write of this tool goes through. See
    ``ModelSelector.render`` for what is written; nothing outside the
    selector's branches changes, and the file is rewritten only when its text
    does.

    Args:
        file_path: Path to the services file
        updated_profiles: model id -> profile, in the merger's shape
        protected_profile_keys: Model ids whose deprecated flag is never changed
        dry_run: If True, return the new text without writing it

    Returns:
        The new file content

    Raises:
        FormatError: The file is refused, or the profiles cannot be written into it
        OSError: The file cannot be read or written
    """
    selector = read_selector(file_path)
    text = selector.render(updated_profiles, protected_profile_keys)
    if not dry_run and text != selector.text:
        with open(file_path, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
    return text
