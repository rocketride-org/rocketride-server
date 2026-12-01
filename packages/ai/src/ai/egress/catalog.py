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
The provider catalog: where each provider's key goes (egress proxy plan §4, §6.1).

The proxy needs three facts per provider to swap a key into a request:

- where the provider expects its key (a header, with or without a prefix such
  as ``Bearer ``, or a query parameter): the slot the proxy writes the real key
  into, and the slot a client with no hook carries the label in;
- the upstream origin when the account does not name its own (OpenAI's is
  fixed; a Qdrant cluster's is the account's);
- the path a client's base URL ends with (OpenAI's SDK expects ``/v1`` in its
  base URL; Anthropic's adds ``/v1`` itself), so ``self.server.credential``
  can hand the client a URL it can use as it is.

Placements that rewrite a path segment (Telegram's ``/bot<key>/``), a whole URL
(a webhook account), a signature (AWS SigV4, Azure Shared Key) or a WebSocket
frame are added with the stages that build them (plan §15, E3 and E4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Mapping, Optional
from urllib.parse import urlsplit

from .usage import USAGE_KINDS

#: The placement kinds this module can apply. ``frame`` is a WebSocket
#: provider that takes its key inside one kind of JSON frame (Discord's IDENTIFY).
PLACEMENT_KINDS = ('header', 'query', 'frame')


class CatalogError(ValueError):
    """A catalog entry that cannot be used, or a provider the catalog does not know."""


@dataclass(frozen=True)
class Placement:
    """
    Where a provider expects its key.

    Attributes:
        kind: ``header``, ``query`` or ``frame``.
        name: The header's or the query parameter's name; for ``frame``, the
            JSON pointer (RFC 6901) of the key inside the frame, such as ``/d/token``.
        prefix: Text before the key in a header, such as ``Bearer ``.
        when: For ``frame``, the frames the key goes into: pairs of a JSON
            pointer and the values it may hold (Discord: ``(('/op', (2, 6)),)``,
            IDENTIFY and RESUME). A label in any other frame, or anywhere else
            in a matching frame, is never replaced.
    """

    kind: str
    name: str
    prefix: str = ''
    when: tuple = ()

    def __post_init__(self) -> None:
        """
        Check the placement.

        Raises:
            CatalogError: An unknown kind, no name, a prefix off a header, or a
                frame placement that is not a JSON pointer with a condition.
        """
        if self.kind not in PLACEMENT_KINDS:
            raise CatalogError(f'A placement kind is one of {PLACEMENT_KINDS}, not {self.kind!r}')
        if not self.name:
            raise CatalogError('A placement names its header, query parameter or JSON pointer')
        if self.prefix and self.kind != 'header':
            raise CatalogError('Only a header placement takes a prefix')
        if self.kind == 'frame':
            if not self.name.startswith('/'):
                raise CatalogError(f'A frame placement names a JSON pointer, not {self.name!r}')
            if not self.when or not all(
                isinstance(p, str) and p.startswith('/') and isinstance(v, tuple) and v for p, v in self.when
            ):
                raise CatalogError('A frame placement names the frames its key goes into')
        elif self.when:
            raise CatalogError('Only a frame placement takes a condition')


@dataclass(frozen=True)
class Provider:
    """
    One provider's catalog entry.

    Attributes:
        name: The provider's name, as it appears in the proxy path ``/h/<name>/``.
        placement: Where its key goes.
        origin: The upstream origin when the account names none (``''`` when
            every account must name its own, as a Qdrant cluster does).
        client_base: The path a client's base URL ends with (``/v1`` for OpenAI).
        usage: How its responses report token usage (``openai``,
            ``anthropic``, ``gemini``), or ``''`` for bytes only.
        include_usage: Whether the relay may add ``stream_options.include_usage``
            to its streaming JSON requests (OpenAI-compatible APIs that accept it).
    """

    name: str
    placement: Placement
    origin: str = ''
    client_base: str = ''
    usage: str = ''
    include_usage: bool = False

    def __post_init__(self) -> None:
        """
        Check the entry.

        Raises:
            CatalogError: A name that cannot be a path segment, an origin that
                is not https://host[:port] (plain http on loopback only), or a
                client base that does not start with ``/``.
        """
        # Step 1: the name is one path segment
        if not self.name or not all(c.isalnum() or c in '-_' for c in self.name):
            raise CatalogError(f'A provider name is letters, digits, "-" or "_", not {self.name!r}')

        # Step 2: a fixed origin is exactly scheme://host[:port]: no user
        # information, path, query or fragment, and a port that is a port.
        # Plain http only on loopback (a local server, a test's stand-in
        # provider), judged by the parsed host: in
        # http://127.0.0.1:80@api.example.com the text before "@" is user
        # information and the host is api.example.com
        if self.origin:
            try:
                url = urlsplit(self.origin)
                port = url.port
            except ValueError:
                raise CatalogError(f'A provider origin is https://host[:port], not {self.origin!r}') from None
            loopback = url.hostname in ('127.0.0.1', 'localhost', '::1')
            if (
                not url.hostname
                or '@' in url.netloc
                or port == 0
                or self.origin != f'{url.scheme}://{url.netloc}'
                or not (url.scheme == 'https' or (url.scheme == 'http' and loopback))
            ):
                raise CatalogError(f'A provider origin is https://host[:port], not {self.origin!r}')

        # Step 3: the client base is a path or nothing
        if self.client_base and not self.client_base.startswith('/'):
            raise CatalogError(f'A client base starts with "/", not {self.client_base!r}')

        # Step 4: a usage kind the taps can read; include_usage only with OpenAI's
        if self.usage and self.usage not in USAGE_KINDS:
            raise CatalogError(f'A usage kind is one of {USAGE_KINDS}, not {self.usage!r}')
        if self.include_usage and self.usage != 'openai':
            raise CatalogError('include_usage applies to OpenAI-compatible streams only')


class Catalog:
    """The providers the proxy knows, by name."""

    def __init__(self, providers: Iterable[Provider] = ()) -> None:
        """
        Args:
            providers: The entries; a name may appear once.

        Raises:
            CatalogError: A name appears twice.
        """
        self._providers: Dict[str, Provider] = {}
        for provider in providers:
            if provider.name in self._providers:
                raise CatalogError(f'The catalog names {provider.name!r} twice')
            self._providers[provider.name] = provider

    @classmethod
    def from_mapping(cls, entries: Mapping[str, Mapping]) -> 'Catalog':
        """
        Build a catalog from plain data, as it is stored.

        Args:
            entries: ``{name: {placement: {kind, name, prefix}, origin, client_base}}``.

        Returns:
            The catalog.

        Raises:
            CatalogError: An entry is not well formed.
        """
        providers = []
        for name, entry in entries.items():
            try:
                fields = dict(entry['placement'])
                # stored as {pointer: [values]}; held as pairs of tuples, so the entry stays hashable
                if 'when' in fields:
                    fields['when'] = tuple((p, tuple(v)) for p, v in dict(fields['when']).items())
                placement = Placement(**fields)
                providers.append(
                    Provider(
                        name=name,
                        placement=placement,
                        origin=entry.get('origin', ''),
                        client_base=entry.get('client_base', ''),
                        usage=entry.get('usage', ''),
                        include_usage=bool(entry.get('include_usage', False)),
                    )
                )
            except (KeyError, TypeError) as error:
                raise CatalogError(f'Catalog entry {name!r} is not well formed: {error}') from None
        return cls(providers)

    def get(self, name: str) -> Optional[Provider]:
        """
        The provider of that name, or None.

        Args:
            name: The provider's name.

        Returns:
            The entry, or None.
        """
        return self._providers.get(name)

    def __contains__(self, name: object) -> bool:
        """Whether the catalog knows the provider."""
        return name in self._providers

    def __iter__(self):
        """The entries, in the order they were given."""
        return iter(self._providers.values())


def _bearer(name: str, origin: str = '', client_base: str = '', usage: str = 'openai') -> Provider:
    """An entry whose key is ``Authorization: Bearer <key>`` (every OpenAI-compatible API)."""
    return Provider(name, Placement('header', 'authorization', 'Bearer '), origin, client_base, usage)


#: The starting catalog. The full catalog is built in E2 and stored centrally,
#: extensible per org (plan §4); the credential test run when an account is
#: saved checks each entry against the live provider.
#:
#: Origins and base paths are the ones the nodes call today (each cited from the
#: node's own code: ``llm_perplexity/perplexity.py:73``,
#: ``llm_qwen/qwen_client.py:33-37``, ``llm_glm/services.json:95-100``,
#: ``cloud_tts/elevenlabs_tts.py:18`` …). The key's slot is each provider's
#: documented one. An empty origin means the account names it: a Qdrant
#: cluster, a DashScope region, or any OpenAI-compatible server, whose account
#: origin may then carry its base path too.
#:
#: ``include_usage`` is on for OpenAI only. The nodes already ask for stream
#: usage themselves and retry without it where a provider refuses it
#: (``llm_native_stream.py:487``); forcing it at the proxy would defeat that
#: retry on a provider that does not accept it.
DEFAULT_CATALOG = Catalog(
    [
        Provider(
            name='openai',
            placement=Placement('header', 'authorization', 'Bearer '),
            origin='https://api.openai.com',
            client_base='/v1',
            usage='openai',
            include_usage=True,
        ),
        Provider(
            name='anthropic',
            placement=Placement('header', 'x-api-key'),
            origin='https://api.anthropic.com',
            usage='anthropic',
        ),
        Provider(
            name='gemini',
            placement=Placement('header', 'x-goog-api-key'),
            origin='https://generativelanguage.googleapis.com',
            usage='gemini',
        ),
        _bearer('mistral', 'https://api.mistral.ai'),
        _bearer('xai', 'https://api.x.ai', '/v1'),
        _bearer('perplexity', 'https://api.perplexity.ai'),
        _bearer('deepseek', 'https://api.deepseek.com', '/v1'),
        _bearer('zai', 'https://api.z.ai', '/api/paas/v4'),
        _bearer('moonshot', 'https://api.moonshot.ai', '/v1'),
        _bearer('gmi', 'https://api.gmi-serving.com', '/v1'),
        _bearer('minimax', 'https://api.minimax.io', '/v1'),
        _bearer('qianfan', 'https://qianfan.baidubce.com', '/v2'),
        _bearer('dashscope', '', '/compatible-mode/v1'),
        _bearer('nebius', 'https://api.tokenfactory.nebius.com', '/v1'),
        _bearer('openai_compatible'),
        _bearer('cohere', 'https://api.cohere.com', usage=''),
        _bearer('rime', 'https://users.rime.ai', usage=''),
        Provider(
            name='elevenlabs',
            placement=Placement('header', 'xi-api-key'),
            origin='https://api.elevenlabs.io',
        ),
        # Discord: its REST API takes ``Authorization: Bot <token>``; its gateway
        # (a WebSocket, the ws relay) takes the token inside IDENTIFY (op 2) and
        # RESUME (op 6) as ``d.token``, and nowhere else
        Provider(
            name='discord',
            placement=Placement('header', 'authorization', 'Bot '),
            origin='https://discord.com',
            client_base='/api/v10',
        ),
        Provider(
            name='discord_gateway',
            placement=Placement('frame', '/d/token', when=(('/op', (2, 6)),)),
            origin='https://gateway.discord.gg',
        ),
        Provider(
            name='qdrant',
            placement=Placement('header', 'api-key'),
        ),
        Provider(
            name='pipedrive',
            placement=Placement('query', 'api_token'),
            origin='https://api.pipedrive.com',
            client_base='/v1',
        ),
    ]
)
