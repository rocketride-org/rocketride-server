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
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Every media ``BEGIN`` in the tree describes its own stream, because nothing fills it in now.

The engine used to build the descriptor for a media ``BEGIN`` from the object it was
reading: a producer could send an empty payload, or a payload with no mime and no stream
number, and a receiver still got a full one. It no longer does - the producer's bytes are
forwarded as sent - so anything a producer leaves out is simply absent at the far end.

That is a trap for the NEXT producer, not just the ones that were missed: nothing fails at
the send, nothing fails in a node test that only reads its own output, and the loss shows
up as a missing key in somebody else's metadata. Three producers were in fact missed when
the injection was removed - one found by review, one by a hand search, one by this scan.

So the rule is read off the tree, with no engine and no run: every call that begins a media
stream is found by parsing the source, and each is required to describe the stream it
begins. A new node that sends a bare ``BEGIN`` fails here, named, with the line.

WHAT COUNTS AS DESCRIBING IT. ``source_mime`` and ``stream_index`` are the two the engine
filled in from facts the producer always has - the mime it passes to the writer beside the
payload, and the stream's number on its lane (``next_stream_index``). ``size`` is not
required: a producer streaming from a provider cannot know the total before the first byte,
and an absent size is honest where a guessed one is not.
"""

from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

#: packages/ai/tests/ai/modules/task -> the tree's root
_REPO_ROOT = Path(__file__).resolve().parents[6]

#: The two trees that hold media producers
_TREES = (_REPO_ROOT / 'nodes' / 'src', _REPO_ROOT / 'packages' / 'ai' / 'src')

#: The engine's three media writers, and the lane each one begins
_WRITERS = {'writeImage': 'image', 'writeAudio': 'audio', 'writeVideo': 'video'}

#: The helpers that build a whole ``BEGIN`` payload: a call to one must say both
_BUILDERS = {'image_begin_payload': 'image', 'audio_begin_payload': 'audio', 'video_begin_payload': 'video'}

#: The helpers that send the whole BEGIN/WRITE/END triplet. They fill ``source_mime`` in
#: themselves (they are handed the output mime), so a call needs only the number
_FORWARDERS = {
    'forward_enriched_image': 'image',
    'forward_enriched_audio': 'audio',
    'forward_enriched_video': 'video',
}

#: The comment that excuses an empty payload, with the reason on the same lines. The
#: codebase's own form for a deliberate exception (``# flush-release-ok:`` is another)
_EXCUSE = 'begin-payload-ok:'

#: The file that DEFINES the builders and forwarders: its own calls are the definitions
_DEFINER = 'packages/ai/src/ai/common/avi/descriptor.py'


class Site(NamedTuple):
    """One call in the tree that begins a media stream."""

    where: str
    line: int
    lane: str
    kind: str
    text: str


def _is_begin(node: ast.AST) -> bool:
    """Whether an argument is the ``AVI_ACTION.BEGIN`` marker."""
    return isinstance(node, ast.Attribute) and node.attr == 'BEGIN'


def _name_of(call: ast.Call) -> str:
    """The callee's last name part, for ``a.b()`` or a bare ``b()``."""
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ''


def _enclosing(module: ast.Module) -> Dict[int, ast.AST]:
    """Each statement's line mapped to the function that holds it, for reading excuses."""
    holders: Dict[int, ast.AST] = {}
    for node in ast.walk(module):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for inner in ast.walk(node):
                line = getattr(inner, 'lineno', None)
                if line is not None:
                    holders.setdefault(line, node)
    return holders


def _empty_payload(call: ast.Call, source: str, holder: Optional[ast.AST]) -> Optional[str]:
    """Why this ``BEGIN`` carries no descriptor, or None when it carries one.

    Args:
        call (ast.Call): The writer call.
        source (str): The file's text, for reading the argument and the excuse.
        holder (Optional[ast.AST]): The function the call sits in, if any.

    Returns:
        Optional[str]: The reason it is bare, or None.
    """
    if len(call.args) < 3:
        return 'no payload argument at all'
    argument = call.args[2]
    if isinstance(argument, ast.Constant) and argument.value in (b'', '', None):
        return 'an empty payload'
    if isinstance(argument, ast.Name) and holder is not None:
        # A payload variable that any path in this function sets to empty bytes
        for node in ast.walk(holder):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                if node.value.value in (b'', '', None) and any(
                    isinstance(target, ast.Name) and target.id == argument.id for target in node.targets
                ):
                    return f'{argument.id} is set to empty bytes on one path'
    return None


def _excused(source: str, holder: Optional[ast.AST]) -> bool:
    """Whether the function holding a bare ``BEGIN`` says why it is bare."""
    if holder is None:
        return False
    text = ast.get_source_segment(source, holder) or ''
    return _EXCUSE in text


@lru_cache(maxsize=1)
def _sites() -> Tuple[Tuple[Site, ...], Tuple[Tuple[Site, str], ...]]:
    """Every media ``BEGIN`` site in the tree, and the bare ones with their reason.

    Cached: three rules read the same scan, and parsing both trees is the whole cost.

    Returns:
        Tuple[Tuple[Site, ...], Tuple[Tuple[Site, str], ...]]: the sites, and the ones
        sending no descriptor paired with the reason they are bare.
    """
    sites: List[Site] = []
    bare: List[Tuple[Site, str]] = []
    for tree in _TREES:
        for path in sorted(tree.rglob('*.py')):
            source = path.read_text(encoding='utf-8', errors='replace')
            module = ast.parse(source, filename=str(path))
            holders = _enclosing(module)
            where = str(path.relative_to(_REPO_ROOT)).replace('\\', '/')
            for node in ast.walk(module):
                if not isinstance(node, ast.Call):
                    continue
                name = _name_of(node)
                if not (name in _WRITERS or name in _BUILDERS or name in _FORWARDERS) and not (
                    node.args and _is_begin(node.args[0])
                ):
                    continue
                # Read the call's text only for a call that matched: reading it for every
                # call in both trees re-splits each file per call and turns a two-second
                # scan into a two-minute one
                text = ' '.join((ast.get_source_segment(source, node) or '').split())
                if node.args and _is_begin(node.args[0]):
                    lane = _WRITERS.get(name, 'any')
                    site = Site(where, node.lineno, lane, 'writer' if name in _WRITERS else f'via {name}()', text)
                    sites.append(site)
                    reason = _empty_payload(node, source, holders.get(node.lineno))
                    if reason and not _excused(source, holders.get(node.lineno)):
                        bare.append((site, reason))
                elif name in _BUILDERS and where != _DEFINER:
                    sites.append(Site(where, node.lineno, _BUILDERS[name], 'builder', text))
                elif name in _FORWARDERS and where != _DEFINER:
                    sites.append(Site(where, node.lineno, _FORWARDERS[name], 'forwarder', text))
    return tuple(sites), tuple(bare)


def test_the_tree_still_has_media_producers_to_check():
    """The scan finds producers at all: a scan that matches nothing would pass silently."""
    # The trees first: an rglob over a path that has moved finds nothing and would let
    # every rule below pass without reading a line of product code
    for tree in _TREES:
        assert tree.is_dir(), f'{tree} is not where this scan expects it'

    sites, _bare = _sites()
    kinds = {site.kind for site in sites}
    assert len(sites) > 20, f'the scan found only {len(sites)} media BEGIN sites: {sites!r}'
    assert {'writer', 'builder', 'forwarder'} <= kinds, kinds


def test_no_media_begin_is_sent_without_a_descriptor():
    """A bare or empty ``BEGIN`` reaches a receiver as no metadata at all, so none is sent.

    The engine used to replace an empty payload with a descriptor it built; now
    ``descriptor_from_payload`` answers None for empty bytes and the receiving node adds no
    ``metadata`` key. A producer that genuinely cannot build one says why on the line, with
    ``begin-payload-ok:``, and the reason has to be about the send and not about taste.

    NOTHING IN THE TREE USES THAT ESCAPE TODAY, deliberately: the one site that did was a
    node carrying on with an empty ``BEGIN`` when its own platform library would not
    import, which is a second behaviour nobody runs, and it was deleted rather than
    excused. So this rule currently has no exceptions, and the next person adding one is
    adding the first.
    """
    _sites_found, bare = _sites()
    named = [f'{site.where}:{site.line} ({site.lane}) - {reason}: {site.text[:80]}' for site, reason in bare]
    assert not named, 'a media BEGIN carries no descriptor:\n  ' + '\n  '.join(named)


def test_every_payload_built_for_a_begin_names_the_mime_and_the_stream():
    """The two keys the engine used to fill in are the two every producer must state.

    ``source_mime`` is the mime the producer passes to the writer beside the payload, and
    ``stream_index`` is the stream's number on its lane - both facts the producer has and
    the engine had to guess from. The forwarders fill the mime in themselves, so a call to
    one needs only the number.
    """
    sites, _bare = _sites()
    missing = []
    for site in sites:
        if site.kind == 'builder' and 'source_mime' not in site.text:
            missing.append(f'{site.where}:{site.line} builds a {site.lane} BEGIN with no source_mime')
        if site.kind in ('builder', 'forwarder') and 'stream_index' not in site.text:
            missing.append(f'{site.where}:{site.line} begins a {site.lane} stream with no stream_index')
    assert not missing, 'a media BEGIN payload leaves out what only the producer knows:\n  ' + '\n  '.join(missing)
