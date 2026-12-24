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
A node's credential: ask the server for it in beginGlobal, keep it on the IGlobal.

Three steps and nothing more::

    def beginGlobal(self):
        creds = self.server.credentials('postgres')
        self.pool = connect(creds['fields']['url'])


    def open(self, entry):
        self.cursor = self.IGlobal.pool.cursor()

1. the node asks, over the engine's existing channel to the server;
2. the answer holds everything the node's credential form declares;
3. the node keeps it, or what it built from it, on the IGlobal, and its
   IInstance reads the IGlobal.

An IGlobal belongs to one caller and lives as long as that caller's slot, so a
credential kept there is that caller's and goes when their slot does. A
connection changed while an IGlobal holds it takes effect when that IGlobal is
next built. Nothing here keeps a credential of its own, and nothing
process-wide holds one.

The engine PROCESS is the boundary: a pipeline's nodes share it, so this is
defended against a node reading another node's credential by accident, not
against one that replaces rocketlib's own functions.
"""

from __future__ import annotations

from typing import Any, Iterator, Mapping

#: The channel command the server answers.
CREDENTIAL_GET = 'credential.get'


def _refusal(message: str) -> 'CredentialRefused':
    """
    Tell a server REFUSAL apart from a failure to ask at all.

    The door hands both to us as one exception carrying only text, so the
    telling apart is done on the shape the server refuses in::

        credential.get: <code>: <sentence>

    The sentence is fixed text and quotes no value. The data channel puts the
    command it sent before the server's text, so a refusal arrives as
    ``credential.get: credential.get: <code>: <sentence>``: the channel's
    command is read past first. Anything that is not that
    shape was not a refusal - a timeout, the channel's own error, no channel
    at all - and becomes ``CredentialUnavailable``: nothing was asked, so
    there is nothing the server refused. The whole text is kept as that
    exception's message, because for those cases it is all there is to say.

    Args:
        message: The door's text.
    """
    prefix = f'{CREDENTIAL_GET}: '
    text = message[len(prefix) :] if message.startswith(prefix * 2) else message
    parts = text.split(': ', 2)
    if len(parts) == 3 and parts[0] == CREDENTIAL_GET:
        code, sentence = parts[1], parts[2]
        return CredentialRefused(sentence, code)
    return CredentialUnavailable(message, 'no_channel')


def _frozen(value: Any) -> Any:
    """
    A credential's value, read-only all the way down.

    A credential form may declare a field whose value is itself a mapping or a
    list (a login's user and password, a list of hosts), and a shallow copy
    would hand that inner container back as itself: the node could edit the
    credential through ``creds['fields']['login']['password']``, which is the
    one thing this type promises cannot happen. A mapping becomes a read-only
    view of frozen members, a list or tuple a tuple of them, and a scalar is
    returned as it came.

    Args:
        value: Any part of the server's answer
    """
    from types import MappingProxyType

    if isinstance(value, Mapping):
        return MappingProxyType({key: _frozen(member) for key, member in value.items()})
    # A str is a Sequence too, and is already immutable
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(member) for member in value)
    return value


class CredentialRefused(RuntimeError):
    """The server did not serve a credential, with its own sentence as the message.

    One exception, so a node author writes one ``except``. The message is the
    server's and quotes no value.

    ``code`` is the refusal in a word, for a node that has to BRANCH on why
    rather than only report it - a form that does not declare the type reads
    differently from a connection that is momentarily unavailable. The
    sentence is for a person and may be reworded; the code is what code
    should test. It is the empty string when the refusal carried none.

    Args:
        message: The server's own sentence.
        code: The refusal in a word, if the refusal carried one.
    """

    def __init__(self, message: str, code: str = '') -> None:
        super().__init__(message)
        self.code = code


class CredentialUnavailable(CredentialRefused):
    """The request could not be made at all: nothing was asked and nothing refused.

    A subclass, so a node that catches ``CredentialRefused`` still catches
    this, and one that wants to tell them apart can. The two cases: the
    credential call was made where there is no node to ask for (outside
    ``beginGlobal`` on an IGlobal, with no instance), which is ``no_node``,
    and the channel to the server failed, which is ``no_channel``. Neither is
    retried here: a node that wants to retry says so itself, where it knows
    what it is holding.

    These two codes are the ENGINE's own: nothing was asked, so there is no
    server refusal to carry one.
    """


#: Whose a connection is, as the refusal of :meth:`Credential.require` names it, by the level that owns it.
_WHOSE = {'user': 'yours', 'team': "your team's", 'org': "the organization's"}

#: The code :meth:`Credential.require` refuses with, the server's own for a value its connection does not allow.
NOT_ALLOWED = 'not_allowed'


class Credential(Mapping):
    """
    What the server served, as a read-only mapping::

        creds['fields']     short name -> value: everything the node's
                            credential form declares
        creds['type']       the type served
        creds['scopes']     setting name -> what the connection allows there
        creds['name']       the connection's name
        creds['level']      whose it is: user, team or org
        creds['segments']   the scoped settings whose value is one URL path segment

    A node checks every value it uses for a scoped setting with
    :meth:`require` (or :meth:`allows`), the one comparison the server's
    start check makes too (``ai.common.scopes.allows``).

    Read-only, because a grant that can be edited is a grant that can be
    passed on as a different one. ``repr`` is MASKED to the field names: the
    first thing anyone does while debugging is print the object, and that
    should be harmless. Printing a value it holds still prints the value - the
    mask stops the accident, not the intent.
    """

    __slots__ = ('_body',)

    def __init__(self, body: Mapping[str, Any]) -> None:
        """
        Args:
            body: The server's answer. Each of its parts (``fields``, ``scopes``,
                ``segments``) is taken read-only too, so no part of it can be edited.
        """
        from types import MappingProxyType

        body = {key: _frozen(value) for key, value in dict(body or {}).items()}
        fields = body.get('fields')
        body['fields'] = _frozen(fields) if isinstance(fields, Mapping) else MappingProxyType({})
        scopes = body.get('scopes')
        body['scopes'] = _frozen(scopes) if isinstance(scopes, Mapping) else MappingProxyType({})
        self._body = MappingProxyType(body)

    @property
    def scopes(self) -> Mapping[str, Any]:
        """What the connection allows, by setting name, read-only: ``"*"``, a list (a tuple here) or a range."""
        return self._body['scopes']

    @property
    def name(self) -> str:
        """The connection's name, as its owner gave it."""
        return str(self._body.get('name') or '')

    @property
    def level(self) -> str:
        """Whose the connection is: ``user``, ``team`` or ``org``."""
        return str(self._body.get('level') or '')

    def allows(self, setting: str, value: Any) -> bool:
        """
        Whether the connection allows a value for one of the node's settings.

        A setting the connection names nothing for allows nothing. A list
        value (an array setting) is allowed when every member is. A setting
        the node's ``services.json`` declares one URL path segment
        (``"segment": true``, the answer's ``segments``) admits no value
        holding ``/``, and a pattern's ``*`` never crosses one; any other
        setting's may.

        Args:
            setting: The node's setting, as its ``services.json`` names it in ``scopes``.
            value: The value the node is about to use.

        Returns:
            True when allowed.
        """
        # deferred: rocketlib loads before the ai package, which holds the one comparison
        from ai.common.scopes import allows

        segment = setting in (self._body.get('segments') or ())
        return allows(self.scopes.get(setting), value, segment=segment)

    def require(self, setting: str, value: Any) -> None:
        """
        Refuse a value the connection does not allow for one of the node's settings.

        Call it for each use: a scoped setting may be a parameter, so a
        caller can name a value with each request.

        Args:
            setting: The node's setting.
            value: The value the node is about to use.

        Raises:
            CredentialRefused: Code ``not_allowed``, with the sentence
                ``<connection> (<whose>) does not allow <value>``.
        """
        if self.allows(setting, value):
            return
        if value is None or value == '' or (isinstance(value, (list, tuple)) and not value):
            # deferred: rocketlib loads before the ai package, which holds the one rule
            from ai.common.scopes import allows_some, setting_words

            noun = setting_words(setting)
            if allows_some(self.scopes.get(setting)):
                whose = _WHOSE.get(self.level, 'whose it is not said')
                raise CredentialRefused(
                    f'{self.name or self.type} ({whose}) allows more than one {noun}: choose one', NOT_ALLOWED
                )
            what = f'any {noun}'
        elif isinstance(value, (list, tuple)):
            what = ', '.join(str(member) for member in value if not self.allows(setting, member)) or str(list(value))
        else:
            what = str(value)
        raise self.refusal(what)

    def refusal(self, what: str) -> CredentialRefused:
        """
        The standard refusal of something the connection does not allow, for a node to raise.

        Args:
            what: What is not allowed, as the sentence ends with it (a value, or a description).

        Returns:
            Code ``not_allowed``, with the sentence ``<connection> (<whose>) does not allow <what>``.
        """
        whose = _WHOSE.get(self.level, 'whose it is not said')
        return CredentialRefused(f'{self.name or self.type} ({whose}) does not allow {what}', NOT_ALLOWED)

    def only(self, setting: str) -> Any:
        """
        The one value the connection allows for a setting, when it allows exactly one exact value.

        A node given no value for the setting uses it.

        Args:
            setting: The node's setting.

        Returns:
            The value; None when the connection allows none, several, a
            pattern, or every choice.
        """
        # deferred: rocketlib loads before the ai package, which holds the one rule
        from ai.common.scopes import only

        return only(self.scopes.get(setting))

    @property
    def fields(self) -> Mapping[str, Any]:
        """The credential's fields by short name, read-only.

        An ATTRIBUTE as well as a key, because that is how the node a reader
        copies from reaches them::

            creds = self.server.credentials('openai')
            client = OpenAI(api_key=creds.fields['apikey'])
        """
        return self._body['fields']

    @property
    def type(self) -> str:
        """The credential type served."""
        return self._body.get('type', '')

    def __getitem__(self, key: str) -> Any:
        return self._body[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._body)

    def __len__(self) -> int:
        return len(self._body)

    def __repr__(self) -> str:
        """The field NAMES, never a value."""
        names = ','.join(sorted(self._body.get('fields') or {}))
        return f'<Credential {self._body.get("type", "")} fields={names}>'

    __str__ = __repr__


class BindingServer:
    """
    ``self.server``: the engine's own server, and where this node asks for its credential.

    Everything the engine's own server offers answers through it unchanged;
    ``credentials`` exists here because the credential belongs to the binding
    whose request is building this IGlobal.
    """

    __slots__ = ('_global_server', '_owner')

    def __init__(self, global_server, owner=None):
        """
        Args:
            global_server: The engine's NodeServer, which answers for
                everything that is not a credential.
            owner: The IGlobal, instance or endpoint this server belongs to.
                The ENGINE writes the node and the binding on it, so neither
                comes from anything node code passes.
        """
        # NEVER a wrapper around a wrapper. An instance builds its own over
        # self.IGlobal.server, and that property hands back a BindingServer
        # of its own, so the instance would otherwise hold two layers: every
        # attribute would take two hops, and anything reading what it wraps
        # would find a BindingServer where the engine's server belongs. Take
        # what the inner one wraps, so there is one layer whoever builds it
        if isinstance(global_server, BindingServer):
            global_server = global_server._global_server
        self._global_server = global_server
        self._owner = owner

    def __getattr__(self, name):
        """Everything else is the engine's server, unchanged."""
        return getattr(self._global_server, name)

    def credentials(self, type):  # noqa: A002 - the node author's word
        """
        Ask the server for this node's credential.

        Call it in ``beginGlobal`` and keep what it returns - or the client you
        build from it - on the IGlobal. A self-driven source may call it in
        ``beginEndpoint`` instead: that is the control's own work, and the
        server answers it as such.

        The request carries the type, plus the node and the binding AS THE
        ENGINE WROTE THEM, rather than values passed in here. What that buys
        is accident, not attack: the send
        itself is Python, so any node in the process can build a frame of its
        own naming another node. THE ENGINE PROCESS IS THE BOUNDARY - every
        node of a pipeline runs inside it - and a node that sets out to read
        another node's credential is the published-node audit's business, not
        this surface's.

        Args:
            type: The credential type the node declares.

        It BLOCKS on the server for one round trip, so do not call it on an
        event loop's own thread; ``beginGlobal`` is not one.

        Returns:
            Credential: a read-only mapping with ``fields``, ``type``,
            ``scopes`` (what the connection allows), ``name`` and ``level``.

        Raises:
            CredentialRefused: The server refused, with its own sentence.
            CredentialUnavailable: The call could not be made - no node to
                ask for, or the channel failed. A subclass of the above.
        """
        from .doors import DoorError, _send

        arguments = self._request(str(type))
        try:
            body, _data = _send(CREDENTIAL_GET, arguments)
        except DoorError as exc:
            raise _refusal(str(exc)) from None
        return Credential(body)

    def _request(self, type: str) -> dict:
        """
        The request, with the two members that say who is asking read from the ENGINE.

        The engine writes the node on the IGlobal while it builds it
        (``_rr_node``) and on an instance's handle; it writes the binding of
        the request that is BUILDING the IGlobal (``_rr_binding``) for the
        length of ``beginGlobal``, and an instance reads its own binding from
        its caller. Engine-level work - a self-driven source in
        ``beginEndpoint``, a scan, a listener - has no binding, and the
        member is then ABSENT rather than empty: that is how the server tells
        the two apart.

        Raises:
            CredentialUnavailable: There is no node to ask for, which means
                the call was made where no IGlobal is being built and no
                instance is bound.
        """
        owner = self._owner
        node = getattr(owner, '_rr_node', '') or ''
        binding = getattr(owner, '_rr_binding', None)

        # An instance names its own node and its own binding
        if not node:
            glb = getattr(owner, 'glb', None)
            node = str(getattr(glb, 'id', '') or '')
        if binding is None:
            caller = getattr(owner, 'caller', None)
            binding = getattr(caller, 'correlationId', '') or None

        if not node:
            raise CredentialUnavailable(
                'a credential can be asked for while a node global is being built '
                '(beginGlobal), from a node instance, or from a self-driven '
                "source's beginEndpoint - this call has none of those",
                'no_node',
            )
        if not binding and getattr(owner, '_rr_bound_build', False):
            raise CredentialUnavailable(
                'a credential can be asked for on a node global only while beginGlobal '
                'is running, not after the request that built it has ended',
                'no_node',
            )

        arguments = {'type': type, 'node': node}
        if binding:
            arguments['correlationId'] = str(binding)
        return arguments
