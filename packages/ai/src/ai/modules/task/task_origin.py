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
Where a run was sent from: the app whose code sent it, and the organization that publishes that app.

A run the caller sends is theirs, unless it came from an app. Two things say it did:

1. ``sentFrom`` on the call (``execute``, a spec or ``app`` ``rrext_submit``, ``restart``): the app's registry name.
   The shell sets it on every run an app's client sends, whatever the call passes.
2. A by-reference run (``app``): the server loaded the app's own pipe from a version it serves the caller
   (``app_pipe.resolve_app_pipe``), so the run is that app's.

``appId`` is never read here: it labels whom a run is for, and any caller may set it.

The publisher is the server's own record, never the call's: the org whose store tree serves the loaded version, else
the caller's organization for an app in its own namespace, else the organization that owns the app's namespace
(``account.get_org_of_developer_id``), else none ('').

The mark is a convention, not a boundary. An app's code runs in the shell's own page and can reach the unmarked
client or the session's token; a run it sends that way carries no mark and is the caller's. The mark labels the runs
of honest apps and stops accidents; it does not stop a hostile app.

- :func:`run_origin`: the start's one read of where a sent run came from.
- :func:`sent_from_app`: what consent reads off a control.
- :func:`origin_subject`: an origin as the consent subject it is asked about (the app as a whole).
- :func:`require_restart_origin`: a restart comes from where its run was sent from.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Optional

from ai.account.app_deploy import namespace_of
from ai.credentials.consent import APP, ConsentSubject

from .address import validate_app_id
from .task_control import AppOrigin, AppPipeRef
from .types import TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The argument that names the app a run was sent from.
SENT_FROM_ARGUMENT = 'sentFrom'


def sent_from_argument(args: Mapping[str, Any]) -> Optional[str]:
    """
    The app a call says it was sent from, held to the registry grammar, or None when it names none.

    Args:
        args: The request's arguments.

    Returns:
        The app's registry name, or None.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT (``field='sentFrom'``) for a value that is not ``developerId.slug``.
    """
    value = args.get(SENT_FROM_ARGUMENT)
    return None if value is None else validate_app_id(value, SENT_FROM_ARGUMENT)


async def publisher_org_of(app_id: str, *, own_developer_id: str, own_org_id: str) -> str:
    """
    The organization that publishes an app, from the server's own record of who owns its namespace.

    Args:
        app_id: The app's registry name.
        own_developer_id: The caller's organization's developer id ('' for none).
        own_org_id: The caller's organization's id.

    Returns:
        The caller's organization for an app in its own namespace, else the namespace's owner, else ''.
    """
    namespace = namespace_of(app_id)
    if own_developer_id and namespace == own_developer_id:
        return own_org_id

    from ai.account import account

    return await account.get_org_of_developer_id(namespace) or ''


async def run_origin(
    args: Mapping[str, Any],
    *,
    by_reference: Optional[AppPipeRef],
    own_developer_id: str,
    own_org_id: str,
) -> Optional[AppOrigin]:
    """
    Where a pipeline the caller sends came from: the start reads it here once, and the control keeps it.

    A by-reference run of an app's own pipe is the loaded version's (its app, its version and the org whose store
    tree serves it) when it is sent from that app or with no mark, and also when that app is published by neither
    the caller's organization nor the platform: the pipe that runs is that outside app's, whatever app sent it. A
    run marked as sent from an app (an own or the platform's app's pipe by reference included) is that app's,
    published by the org the server's record names.

    Args:
        args: The request's arguments.
        by_reference: The app pipe the server loaded for the call, or None.
        own_developer_id: The caller's organization's developer id ('' for none).
        own_org_id: The caller's organization's id.

    Returns:
        The origin, or None for a run with no mark and no loaded app pipe.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT (``field='sentFrom'``) for a malformed ``sentFrom``.
    """
    # Step 1: the mark, held to its grammar before anything is asked
    sent_from = sent_from_argument(args)
    own = {'own_developer_id': own_developer_id, 'own_org_id': own_org_id}

    # Step 2: the app pipe the server loaded, when the run is that app's own, or that app is from outside
    if by_reference is not None:
        from ai.account import account

        publisher = by_reference.org_id or await publisher_org_of(by_reference.app_id, **own)
        if sent_from in (None, by_reference.app_id) or publisher not in (own_org_id, account.platform_org_id()):
            return AppOrigin(app_id=by_reference.app_id, publisher_org_id=publisher, version=by_reference.version)

    # Step 3: the app the call was sent from, or none
    if sent_from is None:
        return None
    return AppOrigin(app_id=sent_from, publisher_org_id=await publisher_org_of(sent_from, **own))


def sent_from_app(control: 'TaskControl') -> Optional[AppOrigin]:
    """
    The app a control's run was sent from and its publisher, or None: the one fact consent reads.

    Args:
        control: The control.

    Returns:
        The origin the start recorded, or None for a run sent with no mark and on every published rung.
    """
    return control.sent_from


def origin_subject(origin: AppOrigin) -> ConsentSubject:
    """
    An origin as the subject consent asks about: the app as a whole, by its publisher's organization.

    Args:
        origin: The origin.

    Returns:
        The subject: kind ``app``, the publisher's org id, its developer id, the app's id and the loaded version.
    """
    return ConsentSubject(
        kind=APP,
        publisher_org_id=origin.publisher_org_id,
        publisher=namespace_of(origin.app_id),
        name=origin.app_id,
        version=origin.version,
    )


def require_restart_origin(control: 'TaskControl', args: Mapping[str, Any]) -> None:
    """
    Refuse a restart sent from anywhere but where the control's run was sent from.

    An app's run takes a new pipeline only from that app; a run with no origin, only from a call with no mark.

    Args:
        control: The control the restart names.
        args: The restart's arguments.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT (``field='sentFrom'``) for a malformed or another origin.
    """
    sent_from = sent_from_argument(args)
    held = control.sent_from.app_id if isinstance(control.sent_from, AppOrigin) else None
    if sent_from == held:
        return
    if held is None:
        message = f'This run was not sent from an app, so {sent_from} cannot restart it'
    else:
        message = f'This run was sent from {held}: only {held} can restart it'
    raise TaskError(TaskError.INVALID_ARGUMENT, message, field=SENT_FROM_ARGUMENT)
