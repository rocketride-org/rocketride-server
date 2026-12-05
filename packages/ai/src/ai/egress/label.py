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
The label a node holds in place of a credential (egress proxy plan §3).

A label names the caller's control, an account and the scopes asked for::

    <control>~<account>~<scope>.<scope>

The account part is the id of the node whose credential it names: the
control resolved one keyring row per node with a credential, so the node id
finds it (egress proxy plan §4). Node ids are address segments
(``[A-Za-z0-9_-]``); one longer than 64 characters cannot be a label's, and
the server refuses a credential to such a node when the control starts.

It is not a secret. The proxy honours a label only together with the calling
engine's proof (its per-launch token, and under docker and k8s its address),
so a copy that lands in a log, a trace or an error message is worthless
anywhere else. Beside it every hooked request names its binding part
(``x-rr-binding``, or the login user's last part): the ``correlationId`` of
the request the engine is serving, or :data:`NO_BINDING` when none is. One
engine may hold several controls, so a request that names a binding is
served only when that binding is a live request of the label's own control
on the calling engine, and refused (403 ``not_bound``) otherwise (R396). A
request that names no binding (the explicit none, or no binding part at all)
is not checked against a request: on a private engine exactly one control
holds, it is that control's work; anywhere else it is served on the engine's
hold of the label's control alone and counted apart by state
(``task_identity.unbound_accepted``). Each state has a switch that refuses it
there (``task_identity.NONE_REFUSED``, ``UNHOOKED_REFUSED``), both off; a
carrier in ``task_identity.UNBOUND_CARRIERS`` (a signing SDK's session-token
lane) is served even with a switch on.

Every character in a label is URL-unreserved (``A-Z a-z 0-9 - . _ ~``),
because a label is carried in header values, URL path segments, the AWS
``Credential=`` field, Basic auth and connection URLs. That is why the control
part is the control id's 32 hex digits without its ``=control/`` prefix
(``TaskControl`` ids are ``=control/<uuid4 hex>``): ``=`` and ``/`` are not
unreserved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional, Tuple

#: The prefix every control id carries (``task_control.CONTROL_ID_PREFIX``).
#: Repeated here, not imported, so this package stays standalone until it is
#: wired to the task module.
CONTROL_ID_PREFIX = '=control/'

#: Between the three parts of a label.
PART_SEPARATOR = '~'

#: Between the scopes of a label.
SCOPE_SEPARATOR = '.'

#: The header the base classes' hooks carry the label in. Here, beside the
#: label, so the engine's side (``client.py``) names it without importing the
#: server's relay and FastAPI with it.
CREDENTIAL_HEADER = 'x-rr-credential'

#: The header the base classes' hooks carry the engine's per-launch token in.
ENGINE_HEADER = 'x-rr-engine'

#: The header the hooks carry the binding in: the server-minted
#: ``correlationId`` of the request the egress request is made for (R396).
#: A named binding must be a live request of the label's own control on the
#: calling engine, so node code serving one holder of a shared engine cannot
#: spend another holder's credential under its own request's binding. A
#: request naming no binding is served on the hold alone and counted, as the
#: module says. Never sent upstream.
BINDING_HEADER = 'x-rr-binding'

#: Between a login lane user's label and its binding: ``<type>/<label>/<binding>``.
#: A driver's login carries nothing but the user, so the binding rides there.
BINDING_SEPARATOR = '/'

#: The binding part a hooked request names when no request is current where
#: it is made (engine-level work: a listener's own loop, a scan, a node global
#: being built). Every hook always names a binding part, this value when it
#: has no binding, so the proxy tells a hooked request doing engine-level work
#: (this value) from an unhooked one (no binding part at all): node code that
#: built its client without the gateway's hooks. Never a binding: a
#: ``correlationId`` is 32 hex digits (``uuid4().hex``), and
#: :func:`parse_binding` reads this value before the binding grammar. The C++
#: twin is ``egress::NoBinding`` (R396).
NO_BINDING = '-'

_CONTROL = re.compile(r'[0-9a-f]{32}')
_BINDING = re.compile(r'[A-Za-z0-9_-]{1,64}')
_ACCOUNT = re.compile(r'[A-Za-z0-9_-]{1,64}')
_SCOPE = re.compile(r'[a-z0-9_]{1,64}')


class LabelError(ValueError):
    """
    A label, or one of its parts, is not well formed.

    Its message names the part and the rule it breaks, never the value: the
    label is not secret, but the message reaches logs and error bodies, where
    nothing from a request is quoted.
    """


@dataclass(frozen=True)
class Label:
    """
    One control's claim on one account, with the scopes it asks for.

    Attributes:
        control: The control id's 32 lowercase hex digits, without the
            ``=control/`` prefix.
        account: The id of the node whose credential the label names; the
            proxy finds the keyring row its control resolved for that node.
        scopes: The catalog short names of the scopes asked for, sorted and
            without repeats; empty asks for everything the approval holds.
    """

    control: str
    account: str
    scopes: Tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        """
        Check every part and put the scopes in their one canonical order.

        Raises:
            LabelError: A part holds a character it may not, or is empty.
        """
        # Step 1: the control part, as hex digits only
        if not isinstance(self.control, str) or not _CONTROL.fullmatch(self.control):
            raise LabelError('A label names a control by its 32 lowercase hex digits')

        # Step 2: the account name
        if not isinstance(self.account, str) or not _ACCOUNT.fullmatch(self.account):
            raise LabelError('An account name is 1 to 64 letters, digits, "-" or "_"')

        # Step 3: the scopes, checked one by one, then sorted without repeats
        # so that two labels asking for the same thing are the same string
        scopes = tuple(self.scopes)
        for scope in scopes:
            if not isinstance(scope, str) or not _SCOPE.fullmatch(scope):
                raise LabelError('A scope is 1 to 64 lowercase letters, digits or "_"')
        object.__setattr__(self, 'scopes', tuple(sorted(set(scopes))))

    @classmethod
    def for_control(cls, control_id: str, account: str, scopes: Iterable[str] = ()) -> 'Label':
        """
        Build a label from a full control id.

        Args:
            control_id: The control's id as ``TaskControl`` holds it
                (``=control/<hex>``).
            account: The account's name.
            scopes: The scopes asked for.

        Returns:
            The label.

        Raises:
            LabelError: The control id lacks its prefix, or a part is not
                well formed.
        """
        # Step 1: only a control id in its one spelling is accepted
        if not isinstance(control_id, str) or not control_id.startswith(CONTROL_ID_PREFIX):
            raise LabelError(f'A control id starts with {CONTROL_ID_PREFIX!r}')

        # Step 2: the hex digits after the prefix are the label's control part
        return cls(control_id[len(CONTROL_ID_PREFIX) :], account, tuple(scopes))

    @property
    def control_id(self) -> str:
        """The full control id, as ``TaskControl`` holds it."""
        return f'{CONTROL_ID_PREFIX}{self.control}'

    def __str__(self) -> str:
        """The label as it travels: ``<control>~<account>~<scope>.<scope>``."""
        return PART_SEPARATOR.join((self.control, self.account, SCOPE_SEPARATOR.join(self.scopes)))


def parse_label(text: str) -> Label:
    """
    Read a label as it arrives in a request.

    Args:
        text: The label's text.

    Returns:
        The label.

    Raises:
        LabelError: The text is not three parts, or a part is not well formed.
    """
    # Step 1: exactly three parts
    if not isinstance(text, str):
        raise LabelError('A label is text')
    parts = text.split(PART_SEPARATOR)
    if len(parts) != 3:
        raise LabelError(f'A label has three parts separated by {PART_SEPARATOR!r}')
    control, account, scopes = parts

    # Step 2: an empty scope part asks for everything the approval holds
    return Label(control, account, tuple(scopes.split(SCOPE_SEPARATOR)) if scopes else ())


def parse_binding(text: Optional[str]) -> Optional[str]:
    """
    Read the binding part a request names beside its label (R396), in one of three states.

    The binding is the server-minted ``correlationId`` of the request the
    engine was serving when it made the egress request. A hooked request
    always names a binding part: the binding, or :data:`NO_BINDING` for
    engine-level work (a listener's own loop, a scan, a node global being
    built). A request with no binding part was made without the hooks (a
    node's own client built from ``db_url()`` or ``Credential.headers()``):
    it is unhooked, its own lane (``task_identity.UNHOOKED_REFUSED``).

    The grammar: absent or empty is no part; exactly :data:`NO_BINDING`
    (``-``) is the explicit none, read before the binding grammar, which
    ``-`` alone would otherwise match; anything else must be 1 to 64
    letters, digits, ``-`` or ``_`` (``[A-Za-z0-9_-]{1,64}``).

    Args:
        text: The binding part's text, or None when the request carries none.

    Returns:
        None for no binding part (unhooked), ``''`` for the explicit none
        (hooked engine-level work), else the binding.

    Raises:
        LabelError: The text is neither :data:`NO_BINDING` nor 1 to 64
            letters, digits, ``-`` or ``_``. The message never quotes it.
    """
    if text is None or text == '':
        return None
    if text == NO_BINDING:
        return ''
    if not isinstance(text, str) or not _BINDING.fullmatch(text):
        raise LabelError('A binding is "-" for none, or 1 to 64 letters, digits, "-" or "_"')
    return text
