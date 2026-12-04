# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
An account's listing of its buckets or containers, filtered to what a connection's patterns name (O8, O10).

A storage type that takes patterns (``scopePatterns``) may name one of the
listings here (``scopeListing``): S3's ListBuckets (``GET /``) or Azure's
ListContainers (``GET /?comp=list``). The relay lets that one request through
only for a grant that holds a pattern (``*`` lists every bucket), and filters
its answer:

- it asks for the answer unencoded (``Accept-Encoding: identity``) and reads
  a 200 whole, up to :data:`MAX_LISTING` bytes; another 2xx (a 206's part
  of one) is never relayed, since it is no whole listing to filter; any
  other status is relayed as it is (an error names no bucket);
- an answer holding a DOCTYPE or an ENTITY declaration, or nested deeper
  than :data:`MAX_DEPTH`, is refused before it is parsed (no entity is ever
  expanded, and nothing is written back recursively past that depth): a
  byte check for ASCII-compatible text, then an expat scan that sees the
  declaration in any encoding (UTF-16 included); then it is read with the
  standard library's parser;
- each entry whose name no pattern of the grant names is dropped; everything
  else is kept as it was, the paging markers (S3's ``ContinuationToken``,
  Azure's ``NextMarker``) included, so a page that filters to nothing still
  leads to the next;
- it is written back in its own namespace, with its new length.

S3's and Azure's answers are not signed, so editing one breaks nothing.
Google Cloud Storage's bucket listing needs a project the connection does not
name, so it has none.
"""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, Optional, Sequence, Tuple
from xml.parsers import expat

#: The most of a listing's answer the relay reads: S3 pages ListBuckets at
#: 10,000 buckets, Azure ListContainers at 5,000 containers, each well under this.
MAX_LISTING = 16 * 1024 * 1024

#: The deepest a listing's answer may nest, its root at 1: S3's and Azure's
#: nest 4 or 5 deep (an Azure container's metadata included). Deeper is
#: refused before it is parsed: written back, it would run the standard
#: library's recursive writer past Python's recursion limit.
MAX_DEPTH = 32


class ListingError(Exception):
    """An account's listing that cannot be filtered: too large, encoded, declaring a DOCTYPE or ENTITY, or not the shape."""


@dataclass(frozen=True)
class Listing:
    """
    One account listing the relay filters.

    Attributes:
        name: What a type's ``scopeListing`` names it.
        query: The parameters the request may carry, by name (lower case);
            any other makes it no listing (the type's rules then judge it).
        required: Parameters it must carry, and their values (``comp=list``).
        fixed: Parameters that, when present, must hold one value (``x-id``).
        root: The answer's root element (its local name).
        entries: The element holding the entries, a child of the root.
        entry: An entry's element.
        noun: What an entry is, for a refusal (``bucket``).
    """

    name: str
    query: FrozenSet[str]
    required: Tuple[Tuple[str, str], ...]
    fixed: Tuple[Tuple[str, str], ...]
    root: str
    entries: str
    entry: str
    noun: str

    def matches(self, method: str, path: str, pairs: Sequence[Tuple[str, str]]) -> bool:
        """
        Whether a request is this listing: its method, the account's root, and only its own parameters.

        Args:
            method: The request's method.
            path: The path as forwarded, raw.
            pairs: The query's parameters, as a rule reads them (``rules.query_pairs``).

        Returns:
            True when it is.
        """
        if method != 'GET' or path != '/':
            return False
        held: Dict[str, str] = {}
        for name, value in pairs:
            if name not in self.query or name in held:
                return False
            held[name] = value
        if any(held.get(name) != value for name, value in self.required):
            return False
        return all(held.get(name, value) == value for name, value in self.fixed)


#: The listings a type may name.
LISTINGS: Dict[str, Listing] = {
    listing.name: listing
    for listing in (
        Listing(
            name='s3-list-buckets',
            query=frozenset({'prefix', 'continuation-token', 'max-buckets', 'bucket-region', 'x-id'}),
            required=(),
            fixed=(('x-id', 'ListBuckets'),),
            root='ListAllMyBucketsResult',
            entries='Buckets',
            entry='Bucket',
            noun='bucket',
        ),
        Listing(
            name='azure-list-containers',
            query=frozenset({'comp', 'prefix', 'marker', 'maxresults', 'include', 'timeout'}),
            required=(('comp', 'list'),),
            fixed=(),
            root='EnumerationResults',
            entries='Containers',
            entry='Container',
            noun='container',
        ),
    )
}


def _local(tag: str) -> str:
    """An element's name without its namespace: ``Bucket`` for ``{http://...}Bucket``."""
    return tag.rsplit('}', 1)[-1]


def _declared(*_: object) -> None:
    """An expat handler for a DOCTYPE or an entity declaration: refused, before anything in it is read."""
    raise ListingError('the answer declares a DOCTYPE or an ENTITY')


def _refuse_declarations(body: bytes) -> None:
    """
    Refuse an answer that declares a DOCTYPE or an entity, in whatever encoding it is written, or nests too deep.

    The byte check before it is a cheap pre-filter for ASCII-compatible text
    only: UTF-16 (a byte-order mark, a NUL beside each ASCII character) or
    another encoding hides the declaration from it. Expat reads the text as
    decoded and calls a handler at the declaration's start, so the scan
    refuses it there, before its internal subset is read and before
    ElementTree parses (and would expand) anything. The same scan counts how
    deep elements nest, and refuses one past :data:`MAX_DEPTH` as it opens:
    ElementTree writes a tree back recursively, so a deeper one would end in
    a RecursionError, not a refusal. Text that is not XML is left for
    ElementTree to report.

    Args:
        body: The upstream's 200 answer, whole and unencoded.

    Raises:
        ListingError: A DOCTYPE or an entity declaration, or an element past :data:`MAX_DEPTH`.
    """
    depth = 0

    def opened(*_: object) -> None:
        nonlocal depth
        depth += 1
        if depth > MAX_DEPTH:
            raise ListingError('the answer nests deeper than a listing does')

    def closed(*_: object) -> None:
        nonlocal depth
        depth -= 1

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _declared
    parser.EntityDeclHandler = _declared
    parser.StartElementHandler = opened
    parser.EndElementHandler = closed
    try:
        parser.Parse(body, True)
    except expat.ExpatError:
        pass


def filter_listing(listing: Listing, body: bytes, admits: Callable[[str], bool]) -> bytes:
    """
    A listing's answer with every entry ``admits`` refuses dropped, and nothing else changed.

    Args:
        listing: The listing.
        body: The upstream's 200 answer, whole and unencoded.
        admits: Whether an entry's name is one the grant names (``rules.scopes_admit``).

    Returns:
        The answer, as XML in its own namespace, with its declaration.

    Raises:
        ListingError: Over :data:`MAX_LISTING` bytes, a DOCTYPE or ENTITY
            declaration, nested past :data:`MAX_DEPTH`, XML that does not
            parse, or a root or entries that are not the listing's. The
            message names no bucket.
    """
    # Step 1: bounded, and no declaration a parser could expand: refused before it is parsed
    if len(body) > MAX_LISTING:
        raise ListingError('the answer is larger than the proxy reads')
    folded = body.lower()
    if b'<!doctype' in folded or b'<!entity' in folded:
        raise ListingError('the answer declares a DOCTYPE or an ENTITY')
    _refuse_declarations(body)
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise ListingError('the answer is not XML the proxy reads') from None

    # Step 2: the listing's own shape
    if _local(root.tag) != listing.root:
        raise ListingError('the answer is not the listing asked for')
    namespace: Optional[str] = root.tag[1:].split('}', 1)[0] if root.tag.startswith('{') else None
    holders = [child for child in root if _local(child.tag) == listing.entries]
    if len(holders) > 1:
        raise ListingError('the answer is not the listing asked for')

    # Step 3: each entry kept only when the grant names it; one with no name is dropped too
    for holder in holders:
        for entry in list(holder):
            if _local(entry.tag) != listing.entry:
                continue
            names = [child.text or '' for child in entry if _local(child.tag) == 'Name']
            if len(names) != 1 or not admits(names[0]):
                holder.remove(entry)

    # Step 4: written back in its own namespace (no prefix a reader would not expect)
    try:
        return ElementTree.tostring(root, encoding='utf-8', xml_declaration=True, default_namespace=namespace)
    except ValueError:
        # An element outside the root's namespace cannot be written under it as the default
        raise ListingError('the answer mixes namespaces the proxy does not write back') from None
