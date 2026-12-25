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
One numeric policy for reading JSON that other tools will read too.

Python's ``json`` accepts ``NaN``, ``Infinity`` and ``-Infinity`` as literals and turns an
overflowing exponent such as ``1e400`` into ``inf``. None of the four is JSON, and the difference
is not theoretical: ``JSON.parse`` in the TypeScript client raises on the ``Infinity`` literal, so
a file that one client reads is a syntax error to the other.

Both halves are needed, and one without the other reads as a fix while leaving the hole open:

* ``reject_json_constant`` covers the named literals, which ``parse_constant`` sees;
* ``parse_finite_float`` covers the ones arithmetic produces -- ``1e400`` arrives through
  ``parse_float`` as a finite-looking literal and becomes ``inf`` without it.

Used by ``pipediff`` for a ``.pipe`` read and by the ``validate`` command, and -- through
``refuse_nonfinite`` -- by the client's ``use``, ``submit``, ``validate``, ``restart`` and
``deploy.add`` for a pipeline built in code. What does NOT take this
policy is named in the module that skips it, rather than left for a reader to discover.

Functions:
    dumps_json: Serialize strict JSON, replacing non-finite floats with null on the slow path.
    parse_finite_float: Python's float rounding, refusing overflow and underflow-to-zero.
    reject_json_constant: Refuse NaN, Infinity and -Infinity.
    refuse_nonfinite: The same refusal after the parse, for a reader that takes no hooks, and
        before a send, for a value built in code.
    refuse_underflowing_literals: The underflow half for a reader that takes no hooks, read from
        the file's own text, because by then the parsed value cannot show it.
"""

from __future__ import annotations

import json
import math
from typing import Any

__all__ = [
    'dumps_json',
    'parse_finite_float',
    'refuse_nonfinite',
    'refuse_underflowing_literals',
    'reject_json_constant',
]

#: The digits a JSON5 number may be written with, spelled out rather than tested with
#: ``str.isdigit()``. That method is Unicode-wide and says yes to characters json5 refuses as
#: numbers: measured, U+0663 (Arabic-Indic three), U+00B2 (superscript two) and U+FF11 (fullwidth
#: one) are all ``isdigit()``, json5 takes none of them as a value or a key, and ``float()`` takes
#: two of the three -- so a scan built on ``isdigit()`` would read a literal where the parser saw
#: none, and raise on the third.
_DIGITS = '0123456789'

#: The characters a number may begin with, including the two json5 allows and plain JSON does not:
#: a leading ``+`` and a bare leading ``.``.
_LITERAL_STARTS = '+-.' + _DIGITS

#: A character that makes a digit part of a NAME rather than the start of a number. json5 allows an
#: unquoted key, and an identifier may hold digits, so ``{a1: 2}`` and ``{$a1e5: 2}`` carry digits
#: that are not numbers at all.
_NAME_CHARS = '_$'

_HEX_DIGITS = _DIGITS + 'abcdefABCDEF'

#: What ends a ``//`` comment for json5 -- four characters, no more and no fewer, each decided by
#: asking the library rather than by a notion of "a line boundary":
#:
#: * ``\n`` and ``\r`` end one, as they would anywhere;
#: * **U+2028 and U+2029 also end one.** This is the half that is easy to miss, and missing it is
#:   not cosmetic: with ``{"a": [], // note "tiny": 1e-400}`` json5 reads ``tiny`` as ``0.0``,
#:   so a scan that ran to the next ``\n`` would step over a literal the reader had accepted and
#:   report the file as clean.
#: * U+0085 NEXT LINE, a form feed and a vertical tab are **not** in the set, and must not be:
#:   measured, json5 *refuses* a file with any of them after a ``//`` comment, so none can reach
#:   this scan, and treating one as a terminator would end the comment early and read the words
#:   inside it as document text.
#:
#: Which is why this is not ``str.splitlines()`` logic: that splits on all seven, so it is both
#: right about two of these and wrong about three.
_LINE_ENDS = '\n\r  '


def _replace_nonfinite(value: Any) -> Any:
    """Return ``value`` with non-finite floats replaced by ``None`` (and non-finite dict keys by ``str``)."""
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if not isinstance(value, (dict, list, tuple)):
        return value

    def _wrap(obj: Any) -> tuple[Any, Any]:
        if isinstance(obj, dict):
            return {}, iter(obj.items())
        return [], iter(enumerate(obj))

    root_out, root_it = _wrap(value)
    stack: list[tuple[int, Any, Any]] = [(id(value), root_out, root_it)]
    active: dict[int, Any] = {id(value): root_out}
    while stack:
        obj_id, out, entries = stack[-1]
        try:
            key, item = next(entries)
        except StopIteration:
            stack.pop()
            active.pop(obj_id, None)
            continue
        is_dict = isinstance(out, dict)
        if is_dict and isinstance(key, float) and not math.isfinite(key):
            key = 'NaN' if math.isnan(key) else ('Infinity' if key > 0 else '-Infinity')
        if isinstance(item, float):
            item = None if not math.isfinite(item) else item
        elif isinstance(item, (dict, list, tuple)):
            child_id = id(item)
            if child_id in active:
                item = active[child_id]
            else:
                child_out, child_it = _wrap(item)
                if is_dict:
                    out[key] = child_out
                else:
                    out.append(child_out)
                active[child_id] = child_out
                stack.append((child_id, child_out, child_it))
                continue
        if is_dict:
            out[key] = item
        else:
            out.append(item)
    return root_out


def dumps_json(value: Any, **kwargs: Any) -> str:
    """
    Serialize ``value`` as strict JSON, writing ``null`` for ``NaN``, ``Infinity`` and ``-Infinity``.

    Uses ``allow_nan=False`` on the fast path and only copies containers when a non-finite float is
    encountered, matching JavaScript's ``JSON.stringify`` so strict parsers accept every frame.
    """
    try:
        return json.dumps(value, allow_nan=False, **kwargs)
    except ValueError as exc:
        if not str(exc).startswith('Out of range float values'):
            raise
        default = kwargs.get('default')
        if default is not None:
            kwargs['default'] = lambda obj: _replace_nonfinite(default(obj))
        return json.dumps(_replace_nonfinite(value), allow_nan=False, **kwargs)


def parse_finite_float(literal: str) -> float:
    """
    Parse a JSON float, refusing one that cannot be held as a finite binary64.

    Args:
        literal: The number exactly as the file spells it.

    Returns:
        The value, with Python's ordinary rounding.

    Raises:
        ValueError: When the literal overflows to infinity, or when a nonzero coefficient
            underflows to zero -- either would make two different inputs the same value.
    """
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError(f'numeric literal {literal!r} is outside the supported finite float range')
    # The coefficient decides, not the exponent: 0e-9999 and -0e9999 are legitimate zeros, while a
    # nonzero coefficient that lands on 0.0 has underflowed.
    coefficient = literal.lower().split('e', 1)[0]
    if number == 0.0 and any(digit in '123456789' for digit in coefficient):
        raise ValueError(f'numeric literal {literal!r} underflows the supported finite float range')
    return number


def reject_json_constant(literal: str) -> None:
    """
    Refuse Python's permissive NaN/Infinity extensions to JSON syntax.

    Args:
        literal: The constant the parser met.

    Raises:
        ValueError: Always; the caller turns it into that file's refusal.
    """
    raise ValueError(f'non-JSON numeric constant {literal!r}')


def refuse_nonfinite(value: Any, *, path: str = '', subject: str = '', _seen: set[int] | None = None) -> None:
    """
    Walk a parsed document and refuse any float that is not finite.

    For a reader that cannot take the hooks above. ``json5`` is the case this exists for: it
    accepts ``NaN`` and ``Infinity`` as JSON5 syntax rather than as an extension, and it offers no
    ``parse_float`` or ``parse_constant``, so the only place left to look is the result.

    And for a value built in code, which never was text: ``use``, ``submit``, ``validate``,
    ``restart`` and ``deploy.add`` walk the pipeline they are handed before sending it, because
    ``json.dumps`` writes a non-finite float as the literal ``NaN`` or ``Infinity`` -- not JSON, yet
    accepted by the server's ``json.loads`` -- so the setting would validate and run. Those callers
    pass ``subject``, and the message then reads as the TypeScript client's ``refuseNonFinite``
    does: what the value is, then where the number sits. A value built in code can refer to itself,
    so each container is walked once.

    What this CANNOT see: a literal that underflows. ``1e-400`` is already ``0.0`` by the time a
    walk reaches it, and ``0.0`` is what a plain ``0`` gives too, so the two are the same value and
    no walk can tell them apart. That is not a gap in the policy any more, but it is still not this
    function's job: ``refuse_underflowing_literals`` reads the file's text for it, and a reader on
    this path calls both.

    The path this builds is inside the document -- ``components[0].config.retries`` -- and nothing
    more. Which FILE it came from is the caller's to add, because the caller is the one that knows
    it and already says it for a syntax error; starting the walk at a file name would join a dot
    onto it and read as one address ("pipeline.pipe.components[0]...").

    Args:
        value: The parsed document, or any part of one.
        path: Where in the document this part came from. Left empty by every caller; it is how the
            walk carries its position into itself.
        subject: What the value is (``'the pipeline'``), named first in the message, for a caller
            that sends the value rather than reading it from a file. Empty for a file reader, which
            names the file itself when it wraps the error.
        _seen: The ids of the containers already walked. Left empty by every caller; it is how the
            walk carries its cycle guard into itself.

    Raises:
        ValueError: A float in the document is NaN, inf or -inf.
    """
    # A float is judged: NaN, inf and -inf are the three no JSON reader is obliged to accept
    if isinstance(value, float):
        if not math.isfinite(value):
            if subject:
                raise ValueError(
                    f'{subject} holds the non-finite number {value!r} at {path or "its root"}, which is not '
                    f'JSON; write a finite value, or carry it as a string'
                )
            where = path or 'the document'
            raise ValueError(f'{where} holds the non-finite number {value!r}, which is not JSON')
        return

    # Only a container holds more numbers, and each is walked once: a cycle is json.dumps's to
    # refuse, not a reason to recurse until the stack runs out
    if not isinstance(value, (dict, list, tuple)):
        return
    seen = set() if _seen is None else _seen
    if id(value) in seen:
        return
    seen.add(id(value))

    # An object's entries by key, an array's by index, as the path a reader looks them up by
    if isinstance(value, dict):
        for key, item in value.items():
            refuse_nonfinite(item, path=f'{path}.{key}' if path else str(key), subject=subject, _seen=seen)
        return
    for index, item in enumerate(value):
        refuse_nonfinite(item, path=f'{path}[{index}]', subject=subject, _seen=seen)


def _end_of_literal(text: str, start: int) -> tuple[int, bool]:
    """
    Find where the number literal at ``start`` ends.

    Walked one character at a time rather than matched with a pattern. A pattern over a slice costs
    the slice at every position the scan stops at, which is how a linear scan turns quadratic on a
    long run of digits; and a pattern with optional groups either side of a shared character class
    is the shape that backtracks. There is nothing here to backtrack: each character is looked at
    once and the index only moves forward.

    Args:
        text: The whole file text.
        start: Where a literal may begin, already known to be one of ``_LITERAL_STARTS``.

    Returns:
        ``(end, is_hex)``. ``end`` equals ``start`` when there is no literal here at all -- a lone
        ``-`` or ``.`` -- and ``is_hex`` says the literal is a json5 hex integer, which cannot
        underflow and which ``float()`` refuses outright.
    """
    length = len(text)
    index = start
    if index < length and text[index] in '+-':
        index += 1
    if index + 1 < length and text[index] == '0' and text[index + 1] in 'xX':
        index += 2
        digits_seen = False
        while index < length and text[index] in _HEX_DIGITS:
            index += 1
            digits_seen = True
        return (index, True) if digits_seen else (start, False)

    digits_seen = False
    while index < length and text[index] in _DIGITS:
        index += 1
        digits_seen = True
    if index < length and text[index] == '.':
        index += 1
        while index < length and text[index] in _DIGITS:
            index += 1
            digits_seen = True
    if not digits_seen:
        return start, False
    # An exponent counts only when it is complete: `1e` and `1e+` are not numbers, and a json5 file
    # holding one does not parse, so the scan must not read the `1` and call the rest an exponent.
    if index < length and text[index] in 'eE':
        after = index + 1
        if after < length and text[after] in '+-':
            after += 1
        if after < length and text[after] in _DIGITS:
            index = after
            while index < length and text[index] in _DIGITS:
                index += 1
    return index, False


def refuse_underflowing_literals(text: str) -> None:
    """
    Refuse a number in a file's TEXT that underflows to zero when it is read.

    The underflow half of the policy for a reader that takes no parse hooks. ``refuse_nonfinite``
    cannot do this job and says so: ``1e-400`` is already ``0.0`` when the parse returns, and
    ``0.0`` is what a plain ``0`` gives, so the two are one value and no walk can separate them.
    The digits the file was written with are the only evidence left, which is why this reads text.

    **Runs after the parse, and that is what bounds it.** A file that does not parse has already
    been refused with a parse error, so this only ever sees text the reader accepted. It is not a
    JSON5 validator: it has to step over the strings and comments a VALID file can hold, nothing
    more.

    What it steps over, each measured against the json5 that runs rather than taken from the
    specification:

    * strings in both quote kinds, since json5 allows ``'...'``; escapes are consumed as pairs in
      both, because ``\\'`` is an escape in a double-quoted string too, and a doubled backslash must
      not eat the quote that closes;
    * ``//`` to the end of the line and ``/* ... */``, which do not nest -- the first ``*/`` closes;
    * digits inside an unquoted key, which json5 allows: the ``1`` in ``{a1: 2}`` is part of a name.

    What it deliberately does NOT do: refuse a long integer. Python reads those digits exactly, so
    unlike the TypeScript client's scanner -- which has a third message for an integer past
    2^53 - 1 -- there is nothing here to warn about. Nor does it refuse an overflow: on this path
    ``1e400`` arrives as ``inf`` and ``refuse_nonfinite`` names it, from the parsed document, where
    the message can say where in the document it sits.

    The rule is the one ``parse_finite_float`` applies at the parse, so the two readers agree
    literal by literal: a literal is refused when it reads as ``0.0`` while its coefficient holds a
    digit 1-9. It cannot be a test on the exponent -- measured, ``2.5e-324`` survives as ``5e-324``
    while ``2.47e-324`` reads as ``0.0``, because the line is a rounding decision at half the
    smallest subnormal.

    Which FILE it came from is the caller's to add, for the reason ``refuse_nonfinite`` gives: both
    readers already name the file when they turn a ValueError from here into their own, so a message
    that named it too would name it twice ("Invalid pipeline file 'clock.pipe': the number 1e-400 in
    clock.pipe underflows..."). The TypeScript scanner takes a subject because its callers do not
    wrap; these do.

    Args:
        text: The file's text, exactly as it was read, comments and all.

    Raises:
        ValueError: Naming the FIRST such literal as the file spells it, since a reader fixes one
            at a time.
    """
    length = len(text)
    index = 0
    while index < length:
        char = text[index]

        if char in '"\'':
            quote = char
            index += 1
            while index < length:
                here = text[index]
                if here == '\\':
                    # The pair, whatever it is: an escaped quote, an escaped backslash, or a
                    # backslash-newline, which json5 reads as a line continuation.
                    index += 2
                    continue
                index += 1
                if here == quote:
                    break
            continue

        if char == '/' and index + 1 < length:
            following = text[index + 1]
            if following == '/':
                index += 2
                while index < length and text[index] not in _LINE_ENDS:
                    index += 1
                continue
            if following == '*':
                index += 2
                while index + 1 < length and not (text[index] == '*' and text[index + 1] == '/'):
                    index += 1
                index = min(index + 2, length)
                continue

        if char in _LITERAL_STARTS:
            # A digit after a name character, or after a dot, belongs to what came before. The
            # `index > 0` is load-bearing and was caught by the case for a literal that IS the
            # whole text: with no previous character the test ran on the empty string, and
            # `'' in '_$'` is True in Python, so every such literal read as part of a name and the
            # scan passed over it.
            previous = text[index - 1] if index else ''
            belongs_to_a_name = index > 0 and (previous.isalnum() or previous in _NAME_CHARS or previous == '.')
            if not belongs_to_a_name:
                end, is_hex = _end_of_literal(text, index)
                if end > index:
                    literal = text[index:end]
                    if not is_hex:
                        _refuse_if_underflowing(literal)
                    index = end
                    continue

        index += 1


def _refuse_if_underflowing(literal: str) -> None:
    """
    Apply the one rule to one literal.

    Args:
        literal: The number as the file spells it.

    Raises:
        ValueError: The literal reads as zero although it was written as something else.
    """
    try:
        number = float(literal)
    except ValueError:
        # Not a form ``float()`` reads. A file that parsed holds no such literal, and guessing
        # about one would be worse than passing over it.
        return
    coefficient = literal.lower().split('e', 1)[0]
    if number == 0.0 and any(digit in '123456789' for digit in coefficient):
        raise ValueError(
            f'the number {literal} underflows to zero when it is read, so it would be carried on '
            f'as 0; write a value the file can keep, or carry it as a string'
        )
