# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
What a caller's connection lists, and the refusal when something else is asked for.

A connection lists what it may reach: a vector store's collections, a
tenant, a database. With no proxy in front of the nodes, each node judges a
name against that list itself, and every node judges it the same way: the
one rule (:func:`ai.common.scopes.scopes_admit`) admits a name the list
holds, or one a pattern it holds covers (``*``, ``logs-*``), and a list
holding nothing admits nothing, which is what a pipeline's start says of
such a connection too.

This is where the refusal lives, so a store and a database node refuse in
the same words rather than each writing their own.
"""

from typing import Any, Iterable

from ai.common.scopes import scopes_admit

__all__ = ['TargetRefused', 'admit']


class TargetRefused(PermissionError):
    """A call, or a node's own setting, named something its connection does not list.

    Raised before anything is sent. The message names what was asked for and
    what the connection lists, never a credential value.
    """

    code = 'target_not_granted'


def admit(scopes: Iterable[str], what: str, named: str) -> None:
    """
    Let through what the connection lists, and refuse the rest in one sentence.

    Args:
        scopes: What the connection lists (its ``scopes`` field).
        what: The setting's name, for the person reading a refusal: a
            collection, a tenant, a database.
        named: What was asked for.

    Raises:
        TargetRefused: The connection does not list it.
    """
    listed: Any = tuple(scopes or ())
    if scopes_admit(listed, named):
        return
    covers = ', '.join(f"'{one}'" for one in listed) if listed else 'none'
    raise TargetRefused(f"This connection does not cover the {what} '{named}': it covers {covers}")
