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
Rendering utilities for semantic ``.pipe`` pipeline diffs.

This module turns a :class:`~rocketride.pipediff.model.PipeDiff` (produced by the
pipediff engine) into three presentation formats used by the ``rocketride diff``
command:

    - ``render_human``    : colored, section-grouped text for interactive terminals
    - ``render_json``     : a single JSON-serializable document for tooling
    - ``render_markdown`` : compact, PR-comment-friendly Markdown for the GitHub Action

The renderers share a single normalization pass (``_organize``) so that every
format reports the same set of changes in the same deterministic order,
regardless of the order in which the engine emitted them. This determinism keeps
JSON output stable for snapshot tests and keeps PR comments from churning.

Design notes:
    - The renderers are intentionally *read-only* over the diff model: they never
      construct model objects, so they depend on the model dataclasses for typing
      only (guarded by ``TYPE_CHECKING``). This keeps the reporters free of
      import-time coupling to the engine.
    - ANSI color constants are defined locally rather than imported from
      ``rocketride.cli.ui.colors``. The pipediff package is a library that the CLI
      depends on; importing back into the CLI would invert that layering. The
      constants below mirror the values in ``rocketride/cli/ui/colors.py``.
    - Callers decide whether color is appropriate (TTY detection, ``NO_COLOR``)
      and pass the result via ``use_color``; the renderer itself never inspects
      the environment.

Components:
    render_human: Human-readable, optionally colored diff report
    render_json: JSON-serializable diff document with a summary block
    render_markdown: Compact Markdown diff suitable for embedding in PR comments
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ._pipejson import json_equal

if TYPE_CHECKING:  # pragma: no cover - typing-only imports
    from .model import PipeDiff


# ANSI color codes. These mirror rocketride/cli/ui/colors.py; they are duplicated
# here so the pipediff library does not import from the CLI package (which would
# invert the dependency direction, since the CLI depends on pipediff).
_ANSI_RESET = '\033[0m'
_ANSI_RED = '\033[91m'
_ANSI_GREEN = '\033[92m'
_ANSI_YELLOW = '\033[93m'
_ANSI_GRAY = '\033[90m'

# Change markers shared across all output formats.
_MARK_ADDED = '+'
_MARK_REMOVED = '-'
_MARK_CHANGED = '~'

# Markdown marker glyphs (kept ASCII-safe and unambiguous in PR comments).
_MD_ADDED = '+'
_MD_REMOVED = '-'
_MD_CHANGED = '~'


class _Palette:
    """
    Small helper that applies (or suppresses) ANSI color per change kind.

    When ``use_color`` is false every method returns its argument unchanged, so
    the same rendering code path produces plain text for non-TTY output and for
    ``NO_COLOR`` environments without branching at each call site.
    """

    def __init__(self, use_color: bool):
        """Store whether color escapes should be emitted."""
        self._on = bool(use_color)

    def _wrap(self, code: str, text: str) -> str:
        """Wrap ``text`` in an ANSI ``code``/reset pair when color is enabled."""
        if not self._on:
            return text
        return f'{code}{text}{_ANSI_RESET}'

    def added(self, text: str) -> str:
        """Color ``text`` as an addition (green)."""
        return self._wrap(_ANSI_GREEN, text)

    def removed(self, text: str) -> str:
        """Color ``text`` as a removal (red)."""
        return self._wrap(_ANSI_RED, text)

    def changed(self, text: str) -> str:
        """Color ``text`` as a modification (yellow)."""
        return self._wrap(_ANSI_YELLOW, text)

    def dim(self, text: str) -> str:
        """Color ``text`` as secondary/dim (gray)."""
        return self._wrap(_ANSI_GRAY, text)


# =========================================================================
# NORMALIZATION
# =========================================================================


def _provider_added(node_change: Any) -> Optional[str]:
    """Return the provider to display for an added node."""
    return node_change.provider_new if node_change.provider_new is not None else node_change.provider_old


def _provider_removed(node_change: Any) -> Optional[str]:
    """Return the provider to display for a removed node."""
    return node_change.provider_old if node_change.provider_old is not None else node_change.provider_new


def _organize(diff: 'PipeDiff') -> Dict[str, Any]:
    """
    Collapse a :class:`PipeDiff` into a sorted, de-duplicated intermediate form.

    All three renderers consume this structure so that they agree on both the set
    of reported changes and their ordering. Node changes are aggregated by id: a
    node that has both a provider change and configuration changes (whether the
    engine emitted them as one ``NodeChange`` or several) is merged into a single
    ``changed`` entry.

    Args:
        diff: The pipeline diff to normalize.

    Returns:
        A dictionary with the following keys:
            - ``nodes_added``:   list of ``(id, provider)`` tuples, sorted by id
            - ``nodes_removed``: list of ``(id, provider)`` tuples, sorted by id
            - ``nodes_changed``: list of per-id dicts (provider change + config
              field changes), sorted by id
            - ``edges_added``:   list of ``(from_id, lane, to_id)`` tuples, sorted
            - ``edges_removed``: list of ``(from_id, lane, to_id)`` tuples, sorted
            - ``version_change``: the ``(old, new)`` tuple or ``None``
            - ``layout_changed``: bool
            - ``viewport_changes``: list of ``FieldChange`` for the top-level
              ``viewport`` (non-empty only when the caller opted layout in)
            - ``pipeline_changes``: list of ``FieldChange`` for the top-level
              fields a run reads (``schema``, ``source``, ...), sorted by path
            - ``has_semantic_changes``: bool (delegates to the diff's property)
    """
    nodes_added: List[Tuple[str, Optional[str]]] = []
    nodes_removed: List[Tuple[str, Optional[str]]] = []
    changed: Dict[str, Dict[str, Any]] = {}

    for node_change in diff.node_changes:
        kind = node_change.kind
        if kind == 'added':
            nodes_added.append((node_change.id, _provider_added(node_change)))
        elif kind == 'removed':
            nodes_removed.append((node_change.id, _provider_removed(node_change)))
        else:
            # 'provider', 'config', or any future in-place change kind: fold into
            # a single per-id entry keyed by node id.
            entry = changed.setdefault(
                node_change.id,
                {
                    'id': node_change.id,
                    'provider_old': None,
                    'provider_new': None,
                    'has_provider_change': False,
                    'config_changes': [],
                },
            )
            # JSON equality, not ``!=``: Python treats ``0 == False``, which would
            # drop a real ``0`` -> ``false`` provider change from every report.
            if (node_change.provider_old is not None or node_change.provider_new is not None) and not json_equal(
                node_change.provider_old, node_change.provider_new
            ):
                entry['provider_old'] = node_change.provider_old
                entry['provider_new'] = node_change.provider_new
                entry['has_provider_change'] = True
            for field_change in node_change.field_changes or []:
                entry['config_changes'].append(field_change)

    # Sort config changes within each node for deterministic output.
    nodes_changed: List[Dict[str, Any]] = []
    for entry in changed.values():
        entry['config_changes'] = sorted(
            entry['config_changes'],
            key=lambda fc: (fc.path, fc.kind),
        )
        nodes_changed.append(entry)

    edges_added: List[Tuple[str, str, str, str]] = []
    edges_removed: List[Tuple[str, str, str, str]] = []
    for edge_change in diff.edge_changes:
        quad = (edge_change.from_id, edge_change.lane, edge_change.to_id, getattr(edge_change, 'wire', 'input'))
        if edge_change.kind == 'added':
            edges_added.append(quad)
        elif edge_change.kind == 'removed':
            edges_removed.append(quad)

    return {
        'nodes_added': sorted(nodes_added, key=lambda t: t[0]),
        'nodes_removed': sorted(nodes_removed, key=lambda t: t[0]),
        'nodes_changed': sorted(nodes_changed, key=lambda e: e['id']),
        'edges_added': sorted(edges_added),
        'edges_removed': sorted(edges_removed),
        'version_change': diff.version_change,
        'layout_changed': bool(diff.layout_changed),
        'viewport_changes': sorted(
            getattr(diff, 'viewport_changes', None) or [],
            key=lambda fc: (fc.path, fc.kind),
        ),
        'pipeline_changes': sorted(
            getattr(diff, 'pipeline_changes', None) or [],
            key=lambda fc: (fc.path, fc.kind),
        ),
        'has_semantic_changes': bool(diff.has_semantic_changes),
    }


def _any_output(org: Dict[str, Any]) -> bool:
    """Return True when there is anything at all worth printing."""
    return bool(
        org['nodes_added']
        or org['nodes_removed']
        or org['nodes_changed']
        or org['edges_added']
        or org['edges_removed']
        or org['version_change']
        or org['layout_changed']
        or org['viewport_changes']
        or org['pipeline_changes']
    )


def _fmt_value(value: Any) -> str:
    """
    Render a config value as a compact, readable string.

    Strings are returned bare; every other JSON type (numbers, booleans, ``None``,
    dicts, lists) is serialized with ``json.dumps`` so the type stays unambiguous
    (``null``/``true``/``false``) and nested structures render deterministically.

    A string is JSON-quoted instead when bare text would misread it: when it is
    empty (it would print as nothing), has leading or trailing whitespace (it would
    look trimmed), would itself read as a JSON value (``"true"``, ``"512"``,
    ``"null"``, or the two-character ``""``), holds a character the renderers
    escape, holds text that reads like one of those escapes (see
    :data:`_ESCAPE_LOOKALIKE`), or starts with a quote (so a bare string never reads
    as a quoted one, even after a console has rewritten it). So ``"true"`` and
    ``true`` never print alike, and neither does an escaped character and the text
    of its escape.
    """
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False) if _reads_ambiguously(value) else value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _reads_ambiguously(text: str) -> bool:
    """Report whether a bare string would be mistaken for another value (see :func:`_fmt_value`)."""
    if not text or text != text.strip() or _has_unsafe(text) or _ESCAPE_LOOKALIKE.search(text):
        return True
    if text.startswith('"'):
        return True  # a bare string must never look like a quoted one, on any console
    try:
        json.loads(text)
    except RecursionError:
        return True
    except ValueError:
        return False
    return True


def _visible(text: str) -> str:
    """
    Reduce text to what a reader can tell apart.

    Whitespace runs collapse the way a code span trims and HTML folds them, and
    compatibility forms fold to the character they imitate (U+FF14, the full-width
    digit four, to ``4``; U+FB01, the ``fi`` ligature, to ``fi``). Invisible
    characters are not handled here: they are written as escapes before a pair is
    compared.
    """
    return ' '.join(unicodedata.normalize('NFKC', text).split())


def _fmt_pair(old: Any, new: Any, escape: Any = None) -> Tuple[str, str]:
    """
    Render the two sides of a change so that differing values never read the same.

    Both sides go through :func:`_fmt_value`, which leaves strings bare. That is
    ambiguous exactly when a string meets another type (``512`` -> ``"512"``
    printed as ``512 -> 512``) or when two different strings print alike (``""``
    and the empty string). In those cases strings are JSON-quoted instead, so the
    type change stays visible; same-type string edits keep the compact form.

    ``escape`` is the renderer's escaping (``_term_safe`` for the terminal,
    ``_md_code`` for Markdown). The two sides are compared *after* it, because
    escaping and whitespace folding can make them collide: a reader sees runs of
    spaces collapse in a code span. JSON quoting then keeps them apart. A string
    holding an escaped character is already JSON-quoted by :func:`_fmt_value`, so
    U+202E never prints like the literal text ``\\u202e``.

    Quoting cannot separate two sides that differ only in a compatibility look-alike
    (``gpt-4`` and ``gpt-`` followed by U+FF14, the full-width digit four): both stay
    alike inside their quotes. Those are spelled with ASCII escapes as well, so the
    difference shows as ``\\uff14``.
    """
    escape = escape or _identity

    def alike(left: str, right: str) -> bool:
        return _visible(escape(left)) == _visible(escape(right))

    old_text, new_text = _fmt_value(old), _fmt_value(new)
    if isinstance(old, str) != isinstance(new, str) or alike(old_text, new_text):
        old_text = json.dumps(old, ensure_ascii=False, sort_keys=True)
        new_text = json.dumps(new, ensure_ascii=False, sort_keys=True)
        if alike(old_text, new_text):
            old_text = json.dumps(old, ensure_ascii=True, sort_keys=True)
            new_text = json.dumps(new, ensure_ascii=True, sort_keys=True)
    return old_text, new_text


# Characters that must never reach a terminal or a PR comment verbatim, by Unicode
# category. Controls (Cc): CR and LF can rewrite the line the user is reading, ESC
# starts an ANSI/OSC sequence that can recolor, reposition, or (with OSC 52) touch
# the clipboard, U+009B is an 8-bit CSI and U+0085 a line break. Format characters
# (Cf): the bidi embedding, override, isolate and mark controls can reorder what a
# reviewer reads (Trojan Source), and zero-width spaces and joiners, the BOM, soft
# hyphens and tag characters are invisible, so ``openai`` and ``open<U+200B>ai``
# would print alike. Spaces other than U+0020 (Zs: NBSP, ideographic space) look
# like a plain space, line and paragraph separators (Zl, Zp) break lines, lone
# surrogates (Cs) cannot even be encoded for output, and unassigned code points
# (Cn) may be any of the above in a later Unicode version. A few characters are
# just as invisible but sit in other categories (combining marks, letters,
# symbols): the combining grapheme joiner, the Hangul fillers, the Khmer inherent
# vowels, the Mongolian free variation selectors, the braille blank and the
# variation selectors, so they are listed explicitly. Tab is harmless and is
# left alone. The pattern only pre-selects candidates; the category decides.
_TERM_UNSAFE = re.compile(r'[^\t\x20-\x7e]')
_UNSAFE_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Cn', 'Zl', 'Zp', 'Zs'})
_INVISIBLE_OTHER = frozenset(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0]
    + list(range(0x180B, 0x1810))
    + list(range(0xFE00, 0xFE10))
    + list(range(0xE0100, 0xE01F0))
)


def _is_unsafe(char: str) -> bool:
    """Report whether one character must be escaped (see :data:`_TERM_UNSAFE`)."""
    return unicodedata.category(char) in _UNSAFE_CATEGORIES or ord(char) in _INVISIBLE_OTHER


def _spell_char(char: str) -> str:
    """Spell one character as a visible ``\\xNN``, ``\\uNNNN`` or ``\\UNNNNNNNN`` escape."""
    code = ord(char)
    if code <= 0xFF:
        return f'\\x{code:02x}'
    return f'\\u{code:04x}' if code <= 0xFFFF else f'\\U{code:08x}'


# Text that reads like one of the escapes written above. The reporters write a
# hidden character as one of them, and so does a console that cannot print a
# character (Python's ``backslashreplace``, used by the CLI on a non-UTF-8 stream,
# spells it exactly this way). A value, identifier or path that merely contains such
# text would therefore print the same as the character it names: the six characters
# \u202e as a real U+202E, \u65e5 as a real CJK character on an ASCII console.
# Such text is JSON-quoted, which doubles its backslash, so the two stay apart on
# every console. Windows paths and regular expressions are not touched: C:\Users is
# not an escape, because \U needs eight hex digits.
_ESCAPE_LOOKALIKE = re.compile(r'\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8})')


def _escape_control(match: re.Match) -> str:
    """Spell one unsafe character as an escape; any other character is returned as it is."""
    char = match.group()
    return _spell_char(char) if _is_unsafe(char) else char


# Text that Unicode normalisation (NFC) would rewrite prints exactly like the text it
# would be rewritten to: a decomposed accent (``e`` and U+0301) like the composed
# one (U+00E9), Hangul jamo like their syllable, U+212B ANGSTROM SIGN like U+00C5. A
# node renamed from one spelling to the other would then read as a node removed and
# the same node added, and a changed value as ``x -> x``. The runs of non-ASCII
# characters that NFC would change are therefore spelled out, so the two spellings
# differ on the page as they do in the file. A run takes the character before it,
# because that is what a combining mark attaches to; text that is already
# normalised, which is nearly all of it, is left alone.
_NON_ASCII_RUN = re.compile(r'[\x00-\x7f]?[^\x00-\x7f]+')


def _spell_unnormalized(match: re.Match) -> str:
    """Spell the non-ASCII characters of a run that NFC would rewrite (see :data:`_NON_ASCII_RUN`)."""
    run = match.group()
    if unicodedata.is_normalized('NFC', run):
        return run
    return ''.join(char if char.isascii() else _spell_char(char) for char in run)


def _spell(text: str) -> str:
    """Write every character a reader cannot see or trust as a visible escape (see :data:`_TERM_UNSAFE`)."""
    if not text.isascii():
        text = _NON_ASCII_RUN.sub(_spell_unnormalized, text)
    return _TERM_UNSAFE.sub(_escape_control, text)


def _has_unsafe(text: str) -> bool:
    """Report whether ``text`` holds a character :func:`_spell` would escape."""
    return _spell(text) != text


def _term_safe(text: Any) -> str:
    """
    Escape control characters so untrusted values cannot rewrite the terminal.

    Node ids, providers, lanes, config paths, and config values all come from a
    ``.pipe`` file that the diff itself is meant to review, so they are untrusted
    input. Printing them verbatim lets a crafted value emit ANSI escapes (recolor
    the report, hide lines, move the cursor), a bare CR/LF that fakes extra
    report lines, or bidi controls that reorder what is displayed. Every such
    character is rendered as its ``\\xNN`` (or ``\\uNNNN``) escape instead, and so
    is non-ASCII text that Unicode normalisation would rewrite (a decomposed
    accent), which would otherwise print like its composed twin; tabs and
    printable text pass through unchanged.
    """
    return _spell(str(text))


def _ident(text: Any) -> str:
    """
    Spell an identifier (a node id, an edge endpoint or lane, a config path) for display.

    Identifiers are not values, so they are not quoted merely for holding an escaped
    character: ``a\\u202e`` is the plain way to show an id with a real U+202E in it.
    They are quoted when that spelling would be ambiguous:

    - the id itself holds text that reads like an escape (see :data:`_ESCAPE_LOOKALIKE`).
      JSON quoting doubles the backslash, so ``"a\\\\u202e"`` is the six characters and
      ``a\\u202e`` is the character;
    - it starts with a quote, so an unquoted id never looks like a quoted one;
    - its whitespace would not survive a reader or a Markdown code span: leading or
      trailing whitespace, a tab, or a run of spaces. ``llm_1`` with a trailing space
      prints like ``llm_1``, and ``a b`` with a tab or two spaces prints like ``a b``
      with one. Quoted, the padding sits inside the quotes and the tab is written
      ``\\t``.

    Ordinary ids and paths, which are single words or single-spaced phrases, print as
    they always did.
    """
    text = str(text)
    if text.startswith('"') or _ESCAPE_LOOKALIKE.search(text) or _has_ambiguous_whitespace(text):
        return json.dumps(text, ensure_ascii=False)
    return text


def _has_ambiguous_whitespace(text: str) -> bool:
    """Report whether ``text`` has whitespace that bare text would hide (see :func:`_ident`)."""
    return text != text.strip() or '\t' in text or '  ' in text


def _identity(text: Any) -> str:
    """Return ``text`` as a plain string, applying no escaping."""
    return str(text)


def _summary_counts(org: Dict[str, Any]) -> Dict[str, int]:
    """Compute the integer counts used by summary lines and the JSON summary."""
    config_changes = sum(len(entry['config_changes']) for entry in org['nodes_changed'])
    provider_changes = sum(1 for entry in org['nodes_changed'] if entry['has_provider_change'])
    return {
        'nodes_added': len(org['nodes_added']),
        'nodes_removed': len(org['nodes_removed']),
        'nodes_changed': len(org['nodes_changed']),
        'provider_changes': provider_changes,
        'config_changes': config_changes,
        'edges_added': len(org['edges_added']),
        'edges_removed': len(org['edges_removed']),
        'viewport_changes': len(org['viewport_changes']),
        'pipeline_changes': len(org['pipeline_changes']),
    }


def _summary_phrase(org: Dict[str, Any], fmt=_identity) -> str:
    """
    Build a one-line human summary such as ``2 nodes added, 1 edge removed``.

    Only non-zero categories are included. Top-level pipeline field, viewport,
    version, and layout changes are appended when present. When nothing changed
    the phrase is ``no semantic changes``.

    Args:
        org: The normalized diff produced by :func:`_organize`.
        fmt: Formatter applied to the two version values — the only untrusted
            text this line interpolates. Markdown passes ``_md_code`` so a
            crafted ``version`` cannot break out into headings or mentions in an
            auto-posted PR comment; the human renderer passes ``_term_safe``.
            Defaults to no escaping for plain callers.
    """
    counts = _summary_counts(org)
    parts: List[str] = []

    def _plural(n: int, singular: str) -> str:
        return f'{n} {singular}' if n == 1 else f'{n} {singular}s'

    if counts['nodes_added']:
        parts.append(f'{_plural(counts["nodes_added"], "node")} added')
    if counts['nodes_removed']:
        parts.append(f'{_plural(counts["nodes_removed"], "node")} removed')
    if counts['nodes_changed']:
        parts.append(f'{_plural(counts["nodes_changed"], "node")} changed')
    if counts['edges_added']:
        parts.append(f'{_plural(counts["edges_added"], "edge")} added')
    if counts['edges_removed']:
        parts.append(f'{_plural(counts["edges_removed"], "edge")} removed')

    if counts['pipeline_changes']:
        parts.append(f'{_plural(counts["pipeline_changes"], "pipeline field")} changed')

    if counts['viewport_changes']:
        parts.append(f'{_plural(counts["viewport_changes"], "viewport field")} changed')

    version_change = org['version_change']
    if version_change:
        old_version, new_version = _fmt_pair(version_change[0], version_change[1], fmt)
        parts.append(f'version {fmt(old_version)} → {fmt(new_version)}')

    if org['layout_changed']:
        parts.append('layout changed')

    if not parts:
        return 'no semantic changes'
    return ', '.join(parts)


# =========================================================================
# HUMAN (TEXT) RENDERER
# =========================================================================


def _human_field_line(field_change: Any, palette: _Palette, indent: str = '    ') -> str:
    """
    Render a single FieldChange as an indented, marked text line.

    The path and both values come from the diffed ``.pipe`` files, so each is run
    through :func:`_term_safe` before it reaches the terminal.

    Args:
        field_change: The change to render.
        palette: Applies (or suppresses) color per change kind.
        indent: Leading whitespace: four spaces under a node or ``viewport``
            heading, two directly under a section heading.

    Returns:
        The rendered line.
    """
    path = _term_safe(_ident(field_change.path))
    kind = field_change.kind
    if kind == 'added':
        body = f'{_MARK_ADDED} {path} = {_term_safe(_fmt_value(field_change.new))}'
        return indent + palette.added(body)
    if kind == 'removed':
        body = f'{_MARK_REMOVED} {path} = {_term_safe(_fmt_value(field_change.old))}'
        return indent + palette.removed(body)
    # changed
    old, new = (_term_safe(text) for text in _fmt_pair(field_change.old, field_change.new, _term_safe))
    return indent + palette.changed(f'{_MARK_CHANGED} {path}: ') + f'{old} ' + palette.dim('->') + f' {new}'


def render_human(diff: 'PipeDiff', *, use_color: bool) -> str:
    """
    Render a semantic pipe diff as grouped, optionally colored text.

    The report is organized into up to five sections — ``Nodes`` (additions,
    removals, provider changes), ``Edges`` (added/removed wiring), ``Config``
    (per-node field changes), ``Pipeline`` (the top-level fields a run reads,
    such as ``schema`` and ``source``), and ``Layout`` (the enumerated ``viewport.*``
    changes, present only when the diff was computed with ``include_layout``) —
    followed by standalone ``Version`` and ``Layout: changed`` lines when
    applicable. Change markers are ``+`` (added, green), ``-`` (removed, red),
    and ``~`` (changed, yellow). Empty sections are omitted. Every id, provider,
    lane, path, and value is escaped through :func:`_term_safe`, so a crafted
    ``.pipe`` cannot emit ANSI escapes or fake report lines.

    Args:
        diff: The pipeline diff to render.
        use_color: When True, wrap markers and values in ANSI color escapes. The
            caller is responsible for deciding whether color is appropriate (TTY
            detection and ``NO_COLOR`` honoring live in the CLI); this function
            only applies the choice.

    Returns:
        A newline-joined string with no trailing newline. When there are no
        changes at all the string is ``No semantic changes.``.
    """
    org = _organize(diff)
    palette = _Palette(use_color)

    if not _any_output(org):
        return 'No semantic changes.'

    lines: List[str] = []
    lines.append(f'Pipeline diff: {_summary_phrase(org, _term_safe)}')

    # --- Nodes ---
    if org['nodes_added'] or org['nodes_removed'] or any(e['has_provider_change'] for e in org['nodes_changed']):
        lines.append('')
        lines.append('Nodes')
        for node_id, provider in org['nodes_added']:
            lines.append(
                '  '
                + palette.added(f'{_MARK_ADDED} {_term_safe(_ident(node_id))} ({_term_safe(_fmt_value(provider))})')
            )
        for node_id, provider in org['nodes_removed']:
            lines.append(
                '  '
                + palette.removed(f'{_MARK_REMOVED} {_term_safe(_ident(node_id))} ({_term_safe(_fmt_value(provider))})')
            )
        for entry in org['nodes_changed']:
            if entry['has_provider_change']:
                marker = palette.changed(f'{_MARK_CHANGED} {_term_safe(_ident(entry["id"]))} provider: ')
                provider_old, provider_new = _fmt_pair(entry['provider_old'], entry['provider_new'], _term_safe)
                lines.append(
                    '  ' + marker + f'{_term_safe(provider_old)} ' + palette.dim('->') + f' {_term_safe(provider_new)}'
                )

    # --- Edges ---
    if org['edges_added'] or org['edges_removed']:
        lines.append('')
        lines.append('Edges')
        for from_id, lane, to_id, wire in org['edges_added']:
            suffix = ' (control)' if wire == 'control' else ''
            body = f'{_MARK_ADDED} {_term_safe(_ident(from_id))} --{_term_safe(_ident(lane))}--> {_term_safe(_ident(to_id))}{suffix}'
            lines.append('  ' + palette.added(body))
        for from_id, lane, to_id, wire in org['edges_removed']:
            suffix = ' (control)' if wire == 'control' else ''
            body = f'{_MARK_REMOVED} {_term_safe(_ident(from_id))} --{_term_safe(_ident(lane))}--> {_term_safe(_ident(to_id))}{suffix}'
            lines.append('  ' + palette.removed(body))

    # --- Config ---
    config_nodes = [e for e in org['nodes_changed'] if e['config_changes']]
    if config_nodes:
        lines.append('')
        lines.append('Config')
        for entry in config_nodes:
            lines.append(f'  {_term_safe(_ident(entry["id"]))}')
            for field_change in entry['config_changes']:
                lines.append(_human_field_line(field_change, palette))

    # --- Pipeline (the top-level fields a run reads) ---
    if org['pipeline_changes']:
        lines.append('')
        lines.append('Pipeline')
        for field_change in org['pipeline_changes']:
            lines.append(_human_field_line(field_change, palette, '  '))

    # --- Version / Layout ---
    if org['version_change']:
        old, new = (_term_safe(text) for text in _fmt_pair(*org['version_change'], _term_safe))
        lines.append('')
        lines.append('Version: ' + f'{old} ' + palette.dim('->') + f' {new}')

    if org['viewport_changes']:
        lines.append('')
        lines.append('Layout')
        lines.append('  viewport')
        for field_change in org['viewport_changes']:
            lines.append(_human_field_line(field_change, palette))

    if org['layout_changed']:
        if not org['version_change'] and not org['viewport_changes']:
            lines.append('')
        lines.append(palette.dim('Layout: changed (ui/viewport)'))

    return '\n'.join(lines)


# =========================================================================
# JSON RENDERER
# =========================================================================


def _json_field_change(field_change: Any) -> Dict[str, Any]:
    """Serialize a single FieldChange into a plain dict."""
    return {
        'path': field_change.path,
        'kind': field_change.kind,
        'old': field_change.old,
        'new': field_change.new,
    }


def render_json(diff: 'PipeDiff') -> Dict[str, Any]:
    """
    Render a semantic pipe diff as a single JSON-serializable document.

    The returned structure is stable and deterministically ordered:

        {
            "nodes": {"added": [...], "removed": [...], "changed": [...]},
            "edges": {"added": [...], "removed": [...]},
            "pipeline": [...],
            "viewport": [...],
            "summary": {...}
        }

    Each added/removed node is ``{"id", "provider"}``. Each changed node is
    ``{"id", "provider_change": {"old", "new"} | null, "config_changes": [...]}``
    where every config change is ``{"path", "kind", "old", "new"}``. Edges are
    ``{"from", "lane", "to"}``. ``pipeline`` holds the changes to the top-level
    fields a run reads (``schema``, ``source``, ``project_id``, ``roots``,
    ``parameters``, ``avoidMocks``) in the ``{"path", "kind", "old", "new"}``
    shape. ``viewport`` holds the top-level ``viewport.*``
    field changes in the same shape and is
    empty unless the diff was computed with ``include_layout``. The ``summary``
    block carries counts (including ``pipeline_changes`` and
    ``viewport_changes``), the version change (as
    ``[old, new]`` or ``null``), the layout flag, and the overall
    ``has_semantic_changes`` boolean.

    Args:
        diff: The pipeline diff to render.

    Returns:
        A dict containing only JSON-serializable values.
    """
    org = _organize(diff)

    nodes_added = [{'id': node_id, 'provider': provider} for node_id, provider in org['nodes_added']]
    nodes_removed = [{'id': node_id, 'provider': provider} for node_id, provider in org['nodes_removed']]

    nodes_changed: List[Dict[str, Any]] = []
    for entry in org['nodes_changed']:
        provider_change = None
        if entry['has_provider_change']:
            provider_change = {'old': entry['provider_old'], 'new': entry['provider_new']}
        nodes_changed.append(
            {
                'id': entry['id'],
                'provider_change': provider_change,
                'config_changes': [_json_field_change(fc) for fc in entry['config_changes']],
            }
        )

    edges_added = [
        {'from': from_id, 'lane': lane, 'to': to_id, **({'wire': wire} if wire == 'control' else {})}
        for from_id, lane, to_id, wire in org['edges_added']
    ]
    edges_removed = [
        {'from': from_id, 'lane': lane, 'to': to_id, **({'wire': wire} if wire == 'control' else {})}
        for from_id, lane, to_id, wire in org['edges_removed']
    ]

    counts = _summary_counts(org)
    version_change = list(org['version_change']) if org['version_change'] else None

    summary = {
        **counts,
        'version_change': version_change,
        'layout_changed': org['layout_changed'],
        'has_semantic_changes': org['has_semantic_changes'],
    }

    return {
        'nodes': {'added': nodes_added, 'removed': nodes_removed, 'changed': nodes_changed},
        'edges': {'added': edges_added, 'removed': edges_removed},
        'pipeline': [_json_field_change(fc) for fc in org['pipeline_changes']],
        'viewport': [_json_field_change(fc) for fc in org['viewport_changes']],
        'summary': summary,
    }


# =========================================================================
# MARKDOWN RENDERER
# =========================================================================


def _md_code(text: str) -> str:
    """
    Wrap ``text`` in a Markdown code span, safely handling embedded backticks.

    Per CommonMark, a code span may use a run of N backticks as its delimiter as
    long as the content contains no run of exactly N backticks; padding spaces are
    stripped by the renderer. This picks a delimiter longer than the longest
    internal backtick run so arbitrary values render literally.

    Line breaks and every other unsafe character are written as visible escapes
    (``\\x0a``, ``\\u202e``; see :data:`_TERM_UNSAFE`). A CommonMark code span cannot
    span a blank line, so a newline in an untrusted value (node id, provider, lane,
    config value) would otherwise terminate the span and the enclosing bullet/table
    cell, letting the trailing text render as real Markdown (headings, ``@``
    mentions, links) in the auto-posted PR comment. Escaping rather than folding it
    to a space also keeps ``a\\nb`` and ``a b`` apart. Neutralizing them here — the
    single choke point every value passes through — covers bullets, table cells,
    and the version line at once.

    The empty string has no code-span form: a bare double backtick is read as an
    opening delimiter that pairs with the next value's two-backtick fence, which
    leaves that value's text outside any span as live Markdown. It is rendered as
    the visible JSON empty string ``""`` instead.
    """
    text = _spell(str(text))
    if not text:
        return '`""`'
    if '`' not in text:
        return f'`{text}`'
    longest = max(len(run) for run in re.findall(r'`+', text))
    fence = '`' * (longest + 1)
    return f'{fence} {text} {fence}'


def _md_cell(text: str) -> str:
    """
    Escape an already-code-span-formatted string for a Markdown table cell.

    Callers pass output of :func:`_md_code` (directly, or wrapped by
    :func:`_md_field_change`, whose only extra characters are ``+``/``-``/``→``),
    so every backslash and pipe reaching this function sits inside a code span.

    Two escapes are needed, and only two. GitHub's table parser splits a row on
    ``|`` even inside a code span, so a pipe must be written ``\\|``; the parser
    turns that back into a literal ``|`` before inline parsing, and the code span
    renders it verbatim. A literal newline ends the row, so it is folded to a
    space.

    **Exactly one backslash is added per pipe, whatever already precedes it.** In
    cmark-gfm, the parser GitHub runs, the table-cell scanner accepts either a
    lone backslash or a backslash-escaped punctuation pair and takes the longest
    match, so a run of *n* backslashes before a pipe always parses as *n - 1* lone
    backslashes followed by the escaped pair: the pipe is escaped and the row does
    not split. Unescaping then strips that one backslash and leaves *n - 1* for the
    code span to print verbatim. Doubling the run as well would still not split the
    row; it would render a spurious extra backslash.

    Backslashes not adjacent to a pipe are left alone: inside a code span the inline
    parser performs no backslash unescaping, so doubling them would show up doubled.

    This function assumes code-span input; plain text with backslashes would need a
    different escape, and no caller passes any.
    """
    return str(text).replace('|', '\\|').replace('\n', ' ')


def _md_field_change(field_change: Any) -> str:
    """Render a config FieldChange as a compact Markdown 'change' fragment."""
    if field_change.kind == 'added':
        return f'{_MD_ADDED} {_md_code(_fmt_value(field_change.new))}'
    if field_change.kind == 'removed':
        return f'{_MD_REMOVED} {_md_code(_fmt_value(field_change.old))}'
    old, new = _fmt_pair(field_change.old, field_change.new, _md_code)
    return f'{_md_code(old)} → {_md_code(new)}'


def render_markdown(diff: 'PipeDiff', *, title: Optional[str] = None) -> str:
    """
    Render a semantic pipe diff as compact, PR-comment-friendly Markdown.

    The output leads with a bold one-line summary, then grouped sections: ``Nodes``
    and ``Edges`` as bullet lists, ``Config`` as a table (``Node | Field |
    Change``), ``Pipeline`` as a table (``Field | Change``) of the top-level
    fields a run reads, and — only when the diff was computed with
    ``include_layout`` — a ``Layout`` table of the top-level ``viewport.*`` changes. All node ids,
    providers, lanes, versions, values, and the title are wrapped in code spans;
    add/remove signs are code-spanned so GitHub does not parse nested lists;
    table cells additionally escape ``|`` and newlines so untrusted config values
    cannot break the table or the surrounding comment. Ordering is deterministic,
    so re-running on unchanged input yields byte-identical output.

    Args:
        diff: The pipeline diff to render.
        title: Optional heading text. When provided it is emitted as an ``##``
            heading (inside a code span) above the summary; otherwise no heading
            is emitted.

    Returns:
        A Markdown string with no trailing newline.
    """
    org = _organize(diff)

    lines: List[str] = []
    if title:
        # The title is caller-supplied (the action passes a file path), so it goes
        # through the same code-span escape as every other interpolated value: a
        # newline in it would otherwise end the heading and let the remainder
        # render as real Markdown in the auto-posted comment.
        lines.append(f'## {_md_code(title)}')
        lines.append('')

    lines.append(f'**Pipeline diff:** {_summary_phrase(org, _md_code)}')

    if not _any_output(org):
        return '\n'.join(lines)

    # --- Nodes ---
    provider_changed = [e for e in org['nodes_changed'] if e['has_provider_change']]
    if org['nodes_added'] or org['nodes_removed'] or provider_changed:
        lines.append('')
        lines.append('**Nodes**')
        for node_id, provider in org['nodes_added']:
            lines.append(f'- {_md_code(_MD_ADDED)} {_md_code(_ident(node_id))} ({_md_code(_fmt_value(provider))})')
        for node_id, provider in org['nodes_removed']:
            lines.append(f'- {_md_code(_MD_REMOVED)} {_md_code(_ident(node_id))} ({_md_code(_fmt_value(provider))})')
        for entry in provider_changed:
            provider_old, provider_new = _fmt_pair(entry['provider_old'], entry['provider_new'], _md_code)
            lines.append(
                f'- {_MD_CHANGED} {_md_code(_ident(entry["id"]))} provider: {_md_code(provider_old)} → {_md_code(provider_new)}'
            )

    # --- Edges ---
    if org['edges_added'] or org['edges_removed']:
        lines.append('')
        lines.append('**Edges**')
        for from_id, lane, to_id, wire in org['edges_added']:
            suffix = ' (control)' if wire == 'control' else ''
            lines.append(
                f'- {_md_code(_MD_ADDED)} {_md_code(_ident(from_id))} --{_md_code(_ident(lane))}--> {_md_code(_ident(to_id))}{suffix}'
            )
        for from_id, lane, to_id, wire in org['edges_removed']:
            suffix = ' (control)' if wire == 'control' else ''
            lines.append(
                f'- {_md_code(_MD_REMOVED)} {_md_code(_ident(from_id))} --{_md_code(_ident(lane))}--> {_md_code(_ident(to_id))}{suffix}'
            )

    # --- Config (table) ---
    config_nodes = [e for e in org['nodes_changed'] if e['config_changes']]
    if config_nodes:
        lines.append('')
        lines.append('**Config**')
        lines.append('')
        lines.append('| Node | Field | Change |')
        lines.append('| --- | --- | --- |')
        for entry in config_nodes:
            for field_change in entry['config_changes']:
                node_cell = _md_cell(_md_code(_ident(entry['id'])))
                field_cell = _md_cell(_md_code(_ident(field_change.path)))
                change_cell = _md_cell(_md_field_change(field_change))
                lines.append(f'| {node_cell} | {field_cell} | {change_cell} |')

    # --- Pipeline (the top-level fields a run reads, table) ---
    if org['pipeline_changes']:
        lines.append('')
        lines.append('**Pipeline**')
        lines.append('')
        lines.append('| Field | Change |')
        lines.append('| --- | --- |')
        for field_change in org['pipeline_changes']:
            field_cell = _md_cell(_md_code(_ident(field_change.path)))
            change_cell = _md_cell(_md_field_change(field_change))
            lines.append(f'| {field_cell} | {change_cell} |')

    # --- Version / Layout ---
    if org['version_change']:
        old, new = (_md_code(text) for text in _fmt_pair(*org['version_change'], _md_code))
        lines.append('')
        lines.append(f'**Version:** {old} → {new}')

    # --- Layout (viewport, enumerated only with include_layout) ---
    if org['viewport_changes']:
        lines.append('')
        lines.append('**Layout**')
        lines.append('')
        lines.append('| Field | Change |')
        lines.append('| --- | --- |')
        for field_change in org['viewport_changes']:
            field_cell = _md_cell(_md_code(_ident(field_change.path)))
            change_cell = _md_cell(_md_field_change(field_change))
            lines.append(f'| {field_cell} | {change_cell} |')

    if org['layout_changed']:
        lines.append('')
        lines.append('_Layout (ui/viewport) changed._')

    return '\n'.join(lines)
