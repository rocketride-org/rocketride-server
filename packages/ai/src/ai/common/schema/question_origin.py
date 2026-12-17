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
Which of a question's instructions, context and documents a caller sent.

A caller's question enters a pipeline through the data connection's questions
lane; nodes then pass that same Python object from one to the next, and a node
may add to it (a search replaces its documents, a database node appends context
and instructions). A prompt node carries forward only what a NODE attached, so
it must tell the caller's items from the nodes' on one object.

The entry point records the caller's items on the question, by reference, under
an attribute that is not a field of the Question model: it is never parsed from
the caller's JSON and never written out by ``model_dump``. It rides
``model_copy`` and ``copy.deepcopy`` with the items it names (a deep copy copies
both through one memo), so a node that copies the question cannot turn the
caller's items into its own. A question no entry point recorded (one a node
built) has no caller items.

Identity needs objects nothing else holds. Instructions and documents are model
objects the parse built, but a context item is a plain string, and Python hands
out one shared object for '' and every one-character string (and the JSON
parser one for equal short strings). Each caller string is therefore replaced,
before it is recorded, by an instance of a private ``str`` subclass: equal to
the text, dumped and rendered as the text, and never the same object as a string
a node adds.
"""

from typing import Any, List

#: The attribute that holds the caller's items. A leading underscore keeps it out
#: of the model's fields, so pydantic neither accepts it from JSON nor dumps it.
CALLER_ATTACHMENTS = '_caller_attachments'

#: The question parts a caller's own items are recorded for.
ATTACHMENT_FIELDS = ('instructions', 'context', 'documents')


class _CallerText(str):
    """
    A caller's string, as its own object.

    ``str`` itself may return a shared object for short text; constructing a
    subclass always makes a new one, so the recorded object is the caller's
    alone. It adds nothing else: every ``str`` operation, comparison, dump and
    rendering sees the text.
    """

    __slots__ = ()


def mark_caller_attachments(question: Any) -> None:
    """
    Record every instruction, context item and document a question holds as the caller's.

    Called where a caller's question enters the pipeline, right after it is parsed,
    so everything it holds at that moment is what the caller sent. Replaces any
    earlier record on the object. Each plain-string item is first replaced in its
    list by an equal ``_CallerText``, so the recorded object is the caller's own.

    Args:
        question: The Question parsed from the caller's request.
    """
    sent = []
    for field in ATTACHMENT_FIELDS:
        items = getattr(question, field, None) or []

        # A string may be an object Python shares with any equal string a node
        # adds later: hold the caller's text in an object of its own instead
        for index, item in enumerate(items):
            if isinstance(item, str) and not isinstance(item, _CallerText):
                items[index] = _CallerText(item)

        # Keep the items themselves: holding the references keeps their
        # identities unique for as long as the question lives
        sent.extend(items)
    setattr(question, CALLER_ATTACHMENTS, tuple(sent))


def node_attachments(question: Any, field: str) -> List[Any]:
    """
    Return the items of one question part that a node attached, in their order.

    An item is the caller's when it is the very object the entry point recorded;
    an equal item a node added is a different object and is kept.

    Args:
        question: A question received on a questions lane.
        field: 'instructions', 'context' or 'documents'.

    Returns:
        The part's items, without those the caller sent.

    Raises:
        ValueError: If ``field`` is not one of the recorded parts.
    """
    # Only the recorded parts can be told apart
    if field not in ATTACHMENT_FIELDS:
        raise ValueError(f'no caller record for {field!r}')

    # Identity, not equality: a caller cannot hide a node's item by sending an equal one
    sent = {id(item) for item in getattr(question, CALLER_ATTACHMENTS, ())}
    return [item for item in (getattr(question, field, None) or []) if id(item) not in sent]
