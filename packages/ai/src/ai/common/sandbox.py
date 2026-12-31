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
Restricted Python execution sandbox.

Runs agent-supplied code via RestrictedPython inside a controlled namespace with:

1. **RestrictedPython compilation** — ``compile_restricted`` transforms the AST
   to inject runtime guard calls that prevent attribute/item access escapes.

2. **Safe builtins** — RestrictedPython's ``safe_builtins`` replaces the full
   ``__builtins__``, removing dangerous functions by default. Its ``type``
   takes one argument only (``_OneArgumentType``). The builtins that copy or
   walk a value (list, dict, sorted, max, ...) are the run's own: they read a
   value from outside the script through the iteration guard, and isinstance
   and issubclass take the run's classes for Python's (``_run_builtins``).

3. **Allowlist-only ``__import__``** — a gated ``__import__`` is injected that
   only permits modules explicitly listed in ``allowed_modules``.  Everything
   else raises ``ImportError``.

   A default module hands out only the names on its list in ``_MODULE_NAMES``
   (attribute and ``from ... import``), and only its listed submodules import;
   a name withheld in ``_WITHHELD`` is refused, with what to use instead when
   there is an alternative.
   No attribute, item, iteration or import hands the script a module it may
   not import itself, the builtins module or dict, or a class that creates
   classes; and a module that reaches it another way (a call result) cannot be
   used as an attribute receiver.

   Item and attribute assignment, ``del``, the setattr/delattr builtins and
   the in-place operators go through one write guard, which refuses them on an
   object the script did not create (reached from a module or a library class).
   An in-place operator on anything but a list or dict gives a new value. A copy
   made by a builtin or a slice of a list or tuple is the script's own, its
   items are not. A plain operator and ``*x``/``**d`` in a literal or a call
   are checked the same way (``sum(x, [])`` included). Not covered: methods
   that change a value (append, update, add, ...), one reached through the
   class rather than the instance, and values the script gets back from a
   call other than those builtins (a method, a module function), which are
   not tracked, a type a library call hands out, and a class derived from a
   typing alias (``typing.List[int]``), whose base is Python's own class.

4. **stdout capture** via a ``StringIO``-backed ``print()`` override.

5. **Timeout enforcement** via an isolated worker subprocess whose process
   group is killed and reaped when the timeout expires.
"""

from __future__ import annotations

import ast
import builtins
import collections
import copy
import enum
import functools
import importlib
import inspect
import itertools
import json
import operator
import os
import re
import secrets
import signal
import string
import subprocess
import sys
import threading
import traceback
import typing
import warnings
from types import BuiltinFunctionType, FunctionType, MethodType, MethodWrapperType, ModuleType, UnionType
from typing import Any, Callable, Dict, FrozenSet, Set

from RestrictedPython import RestrictingNodeTransformer, compile_restricted, safe_builtins, PrintCollector
from RestrictedPython.Eval import default_guarded_getiter
from RestrictedPython.Guards import (
    full_write_guard,
    safer_getattr,
    safer_getattr_raise,
)

from RestrictedPython.transformer import copy_locations

from hosting import is_shared_host
from rocketlib.process import MeteredPopen

_TIMEOUT = 20
_MAX_OUTPUT = 51200  # 50 KB

# ── Default allowed modules ─────────────────────────────────────────────────
# Safe, pure-computation modules with no filesystem, network, or OS access.
_DEFAULT_ALLOWED_MODULES = frozenset(
    {
        'math',
        'cmath',
        'decimal',
        'fractions',
        'statistics',
        'random',
        'string',
        'textwrap',
        're',
        'json',
        'csv',
        'collections',
        'itertools',
        'functools',
        'operator',
        'copy',
        'dataclasses',
        'enum',
        'typing',
        'datetime',
        'time',
        'calendar',
        'base64',
        'hashlib',
        'hmac',
        'struct',
        'difflib',
        'pprint',
        'bisect',
        'heapq',
        'array',
        'numbers',
        'unicodedata',
    }
)


def _names(text: str) -> FrozenSet[str]:
    """One module's allowed names, written as a space-separated string."""
    return frozenset(text.split())


# ── Names a script may read from each default module ───────────────────────
# An allow-list per module (and per listed submodule): a name not listed here
# is refused, so a module, helper or name a module gains in a later Python is
# out until it is added. Left out on purpose: names that are other modules,
# internal helpers and main()/test entry points, and the public names in
# _WITHHELD below, each refused, with what to use instead when there is one.
_MODULE_NAMES: Dict[str, FrozenSet[str]] = {
    'math': _names(
        'acos acosh asin asinh atan atan2 atanh cbrt ceil comb copysign cos cosh degrees dist e erf erfc exp exp2 '
        'expm1 fabs factorial floor fma fmod frexp fsum gamma gcd hypot inf isclose isfinite isinf isnan isqrt lcm '
        'ldexp lgamma log log10 log1p log2 modf nan nextafter perm pi pow prod radians remainder sin sinh sqrt '
        'sumprod tan tanh tau trunc ulp'
    ),
    'cmath': _names(
        'acos acosh asin asinh atan atanh cos cosh e exp inf infj isclose isfinite isinf isnan log log10 nan nanj '
        'phase pi polar rect sin sinh sqrt tan tanh tau'
    ),
    'decimal': _names(
        'Clamped Context ConversionSyntax Decimal DecimalException DecimalTuple DivisionByZero DivisionImpossible '
        'DivisionUndefined FloatOperation HAVE_CONTEXTVAR HAVE_THREADS Inexact InvalidContext InvalidOperation MAX_EMAX MAX_PREC MIN_EMIN MIN_ETINY Overflow '
        'ROUND_05UP ROUND_CEILING ROUND_DOWN ROUND_FLOOR ROUND_HALF_DOWN ROUND_HALF_EVEN ROUND_HALF_UP ROUND_UP '
        'Rounded Subnormal Underflow getcontext localcontext setcontext'
    ),
    'fractions': _names('Fraction'),
    'statistics': _names(
        'NormalDist StatisticsError correlation covariance fmean geometric_mean harmonic_mean kde kde_random '
        'linear_regression mean median median_grouped median_high median_low mode multimode pstdev pvariance '
        'quantiles stdev variance'
    ),
    'random': _names(
        'Random SystemRandom betavariate binomialvariate choice choices expovariate gammavariate gauss getrandbits '
        'lognormvariate normalvariate paretovariate randbytes randint random randrange sample shuffle triangular '
        'uniform vonmisesvariate weibullvariate'
    ),
    'string': _names(
        'Template ascii_letters ascii_lowercase ascii_uppercase capwords digits hexdigits octdigits printable '
        'punctuation whitespace'
    ),
    'textwrap': _names('TextWrapper dedent fill indent shorten wrap'),
    're': _names(
        'A ASCII DOTALL I IGNORECASE L LOCALE M MULTILINE Match NOFLAG Pattern PatternError RegexFlag S U UNICODE '
        'VERBOSE X compile error escape findall finditer fullmatch match search split sub subn'
    ),
    'json': _names('JSONDecodeError JSONDecoder JSONEncoder decoder dump dumps load loads'),
    'json.decoder': _names('JSONDecodeError JSONDecoder scanstring'),
    'csv': _names(
        'Dialect DictReader DictWriter Error QUOTE_ALL QUOTE_MINIMAL QUOTE_NONE QUOTE_NONNUMERIC QUOTE_NOTNULL '
        'QUOTE_STRINGS Sniffer excel excel_tab get_dialect list_dialects reader unix_dialect writer'
    ),
    'collections': _names('ChainMap Counter OrderedDict UserDict UserList UserString abc defaultdict deque namedtuple'),
    'collections.abc': _names(
        'AsyncGenerator AsyncIterable AsyncIterator Awaitable Buffer ByteString Callable Collection Container '
        'Coroutine Generator Hashable ItemsView Iterable Iterator KeysView Mapping MappingView MutableMapping '
        'MutableSequence MutableSet Reversible Sequence Set Sized ValuesView'
    ),
    'itertools': _names(
        'accumulate batched chain combinations combinations_with_replacement compress count cycle dropwhile '
        'filterfalse groupby islice pairwise permutations product repeat starmap takewhile tee zip_longest'
    ),
    'functools': _names('cache cached_property cmp_to_key lru_cache partial partialmethod reduce'),
    'operator': _names(
        'abs add and_ call concat contains countOf eq floordiv ge getitem gt index indexOf inv invert is_ is_not '
        'itemgetter le length_hint lshift lt matmul mod mul ne neg not_ or_ pos pow rshift sub truediv truth xor'
    ),
    'copy': _names('Error copy deepcopy error replace'),
    'dataclasses': _names(
        'Field FrozenInstanceError InitVar KW_ONLY MISSING asdict astuple field fields is_dataclass replace'
    ),
    'enum': _names(
        'CONFORM CONTINUOUS EJECT Enum EnumCheck EnumDict Flag FlagBoundary IntEnum IntFlag KEEP NAMED_FLAGS '
        'ReprEnum STRICT StrEnum UNIQUE auto member nonmember property unique verify'
    ),
    'typing': _names(
        'AbstractSet Annotated Any AnyStr AsyncContextManager AsyncGenerator AsyncIterable AsyncIterator Awaitable '
        'BinaryIO ByteString Callable ChainMap ClassVar Collection Concatenate Container ContextManager Coroutine '
        'Counter DefaultDict Deque Dict Final FrozenSet Generator Generic Hashable IO ItemsView Iterable Iterator '
        'KeysView List Literal LiteralString Mapping MappingView Match MutableMapping MutableSequence MutableSet '
        'NamedTuple Never NewType NoDefault NoReturn NotRequired Optional OrderedDict ParamSpec ParamSpecArgs '
        'ParamSpecKwargs Pattern Protocol ReadOnly Required Reversible Self Sequence Set Sized SupportsAbs '
        'SupportsBytes SupportsComplex SupportsFloat SupportsIndex SupportsInt SupportsRound TYPE_CHECKING Text '
        'TextIO Tuple TypeAlias TypeAliasType TypeGuard TypeIs TypeVar TypeVarTuple TypedDict Union Unpack '
        'ValuesView assert_never assert_type cast get_args get_origin get_overloads get_protocol_members is_protocol '
        'is_typeddict'
    ),
    'datetime': _names('MAXYEAR MINYEAR UTC date datetime time timedelta timezone tzinfo'),
    'time': _names(
        'altzone asctime ctime daylight get_clock_info gmtime localtime mktime monotonic monotonic_ns perf_counter '
        'perf_counter_ns process_time process_time_ns sleep strftime strptime struct_time thread_time '
        'thread_time_ns time time_ns timezone tzname'
    ),
    'calendar': _names(
        'APRIL AUGUST Calendar DECEMBER Day FEBRUARY FRIDAY HTMLCalendar IllegalMonthError IllegalWeekdayError '
        'JANUARY JULY JUNE MARCH MAY MONDAY Month NOVEMBER OCTOBER SATURDAY SEPTEMBER SUNDAY THURSDAY TUESDAY '
        'TextCalendar WEDNESDAY calendar day_abbr day_name firstweekday isleap leapdays month month_abbr '
        'month_name monthcalendar monthrange timegm weekday weekheader'
    ),
    'base64': _names(
        'a85decode a85encode b16decode b16encode b32decode b32encode b32hexdecode b32hexencode b64decode b64encode '
        'b85decode b85encode decode decodebytes encode encodebytes standard_b64decode standard_b64encode '
        'urlsafe_b64decode urlsafe_b64encode z85decode z85encode'
    ),
    'hashlib': _names(
        'blake2b blake2s file_digest md5 new pbkdf2_hmac scrypt sha1 sha224 sha256 sha384 sha3_224 sha3_256 sha3_384 sha3_512 sha512 shake_128 shake_256'
    ),
    'hmac': _names('HMAC compare_digest digest digest_size new'),
    'struct': _names('Struct calcsize error iter_unpack pack pack_into unpack unpack_from'),
    'difflib': _names(
        'Differ HtmlDiff IS_CHARACTER_JUNK IS_LINE_JUNK Match SequenceMatcher context_diff diff_bytes '
        'get_close_matches ndiff restore unified_diff'
    ),
    'pprint': _names('PrettyPrinter isreadable isrecursive pformat saferepr'),
    'bisect': _names('bisect bisect_left bisect_right insort insort_left insort_right'),
    'heapq': _names('heapify heappop heappush heappushpop heapreplace merge nlargest nsmallest'),
    'array': _names('ArrayType array typecodes'),
    'numbers': _names('Complex Integral Number Rational Real'),
    'unicodedata': _names(
        'UCD bidirectional category combining decimal decomposition digit east_asian_width is_normalized lookup '
        'mirrored name normalize numeric ucd_3_2_0 unidata_version'
    ),
}

# ── Public names withheld from the lists above ─────────────────────────────
# Each refusal says what the name is and, when there is an alternative, what
# to use instead, so a script (often written by an agent) gets an answer it can
# act on. The names build code from given names or evaluate text as code, read
# or write attributes and items for the script, copy one object's attributes
# onto another, change the class or function they are given, write past the
# sandbox's print(), hand out the class that creates classes, or change state
# shared by every caller in the process.
_SHARED_STATE = ('it changes state shared by the whole process', None)
_PRINTER = "a printer that writes past the sandbox's print()"
_WITHHELD: Dict[str, tuple] = {
    'operator.attrgetter': ('an attribute getter', 'use a lambda instead, such as lambda x: x.name'),
    'operator.methodcaller': ('a method caller', 'use a lambda instead, such as lambda x: x.lower()'),
    'operator.setitem': ('item assignment as a function', 'write obj[key] = value instead'),
    'operator.delitem': ('item deletion as a function', 'write del obj[key] instead'),
    'functools.wraps': ('a wrapper-attribute copier', 'define the wrapper function plainly instead'),
    'functools.update_wrapper': ('a wrapper-attribute copier', 'define the wrapper function plainly instead'),
    'functools.singledispatch': (
        'a generic function that evaluates type hints',
        'use isinstance checks instead; a dict keyed by type(x) matches only the exact type, not subclasses',
    ),
    'functools.singledispatchmethod': (
        'a generic function that evaluates type hints',
        'use isinstance checks instead; a dict keyed by type(x) matches only the exact type, not subclasses',
    ),
    'dataclasses.dataclass': (
        'a class generator',
        'use collections.namedtuple, typing.NamedTuple or a dict instead',
    ),
    'dataclasses.make_dataclass': (
        'a class generator',
        'use collections.namedtuple, typing.NamedTuple or a dict instead',
    ),
    'string.Formatter': ('a custom string formatter', 'use an f-string or the format() builtin instead'),
    'collections.UserString.format': (
        "a wrapper for str's format*() methods, unsafe for the same reason",
        'use an f-string or the format() builtin instead',
    ),
    'collections.UserString.format_map': (
        "a wrapper for str's format*() methods, unsafe for the same reason",
        'use an f-string or the format() builtin instead',
    ),
    'typing.get_type_hints': (
        'type-hint evaluation',
        "use typing.get_origin and typing.get_args on the type itself instead; an origin such as list is Python's "
        'own class, so test it with issubclass(origin, list) (true for a subclass too; a plain class has no origin), '
        'not == or is',
    ),
    'typing.ForwardRef': ('a forward reference by name', 'refer to the type itself instead'),
    'typing.clear_overloads': _SHARED_STATE,
    'copy.dispatch_table': _SHARED_STATE,
    'csv.register_dialect': (
        'it changes state shared by the whole process',
        'pass the dialect options to csv.reader or csv.writer instead',
    ),
    'csv.unregister_dialect': (
        'it changes state shared by the whole process',
        'pass the dialect options to csv.reader or csv.writer instead',
    ),
    'csv.field_size_limit': _SHARED_STATE,
    'calendar.setfirstweekday': (
        'it changes state shared by the whole process',
        'pass firstweekday to calendar.Calendar or calendar.TextCalendar instead',
    ),
    'calendar.LocaleTextCalendar': (
        'it changes state shared by the whole process',
        'use calendar.TextCalendar instead',
    ),
    'calendar.LocaleHTMLCalendar': (
        'it changes state shared by the whole process',
        'use calendar.HTMLCalendar instead',
    ),
    'enum.global_enum': _SHARED_STATE,
    'enum.global_enum_repr': _SHARED_STATE,
    'enum.global_flag_repr': _SHARED_STATE,
    'enum.global_str': _SHARED_STATE,
    'enum.EnumType': (
        'a class that creates classes',
        "derive from enum.Enum in a class statement, or call enum.Enum('Name', 'A B'), instead",
    ),
    'enum.EnumMeta': (
        'a class that creates classes',
        "derive from enum.Enum in a class statement, or call enum.Enum('Name', 'A B'), instead",
    ),
    # Mutable objects every caller in the process shares: a script may not change or read them
    'hashlib.algorithms_available': (
        'a set shared by the whole process',
        'call hashlib.new(name), which raises ValueError for an unknown name, instead',
    ),
    'hashlib.algorithms_guaranteed': (
        'a set shared by the whole process',
        'call hashlib.new(name), which raises ValueError for an unknown name, instead',
    ),
    'decimal.DefaultContext': (
        'a context shared by the whole process',
        'use decimal.localcontext(prec=...), decimal.Context(prec=...) or decimal.getcontext() instead',
    ),
    'decimal.BasicContext': (
        'a context shared by the whole process',
        'use decimal.localcontext(prec=...), decimal.Context(prec=...) or decimal.getcontext() instead',
    ),
    'decimal.ExtendedContext': (
        'a context shared by the whole process',
        'use decimal.localcontext(prec=...), decimal.Context(prec=...) or decimal.getcontext() instead',
    ),
    'random.seed': (
        'it sets the random generator shared by the whole process',
        'use random.Random(seed) for a generator of your own instead',
    ),
    'random.setstate': (
        'it sets the random generator shared by the whole process',
        'use random.Random(seed) for a generator of your own instead',
    ),
    'random.getstate': (
        'it reads the random generator shared by the whole process',
        'use random.Random(seed) for a generator of your own instead',
    ),
    'textwrap.TextWrapper.unicode_whitespace_trans': (
        'a table shared by the whole process',
        'use str.translate with a table of your own instead',
    ),
    'calendar.HTMLCalendar.cssclasses': ('a list shared by the whole process', None),
    'calendar.HTMLCalendar.cssclasses_weekday_head': ('a list shared by the whole process', None),
    # In-place operations as functions: the operator itself goes through the sandbox's write guard
    **{
        f'operator.{name}': ('an in-place operation as a function', f'use the operator instead: x {symbol} y')
        for name, symbol in (
            ('iadd', '+='),
            ('iconcat', '+='),
            ('isub', '-='),
            ('imul', '*='),
            ('imatmul', '@='),
            ('itruediv', '/='),
            ('ifloordiv', '//='),
            ('imod', '%='),
            ('ipow', '**='),
            ('ilshift', '<<='),
            ('irshift', '>>='),
            ('iand', '&='),
            ('ior', '|='),
            ('ixor', '^='),
        )
    },
    'typing.overload': (
        'it records functions in a registry shared by the whole process',
        'leave out the overload stubs and define the one function instead',
    ),
    're.purge': (
        'it clears the pattern cache shared by the whole process',
        'compile a pattern once with re.compile and reuse it instead',
    ),
    'abc.ABCMeta.register': (
        'it changes a registry shared by the whole process',
        'list the extra class in your own isinstance checks instead, such as isinstance(x, (numbers.Integral, MyClass))',
    ),
    # Decorators that change the class or function they are given (a library's too)
    'functools.total_ordering': (
        'a class decorator that adds comparison methods to the class it is given',
        'pass key=... or key=functools.cmp_to_key(compare) to sorted, min or max instead',
    ),
    'typing.runtime_checkable': (
        'a decorator that changes the protocol class it is given',
        "check each method you need with hasattr(x, 'name') instead",
    ),
    **{
        f'typing.{name}': (
            'a marker that sets an attribute on the object it is given',
            'leave it out instead: it has no effect when the code runs',
        )
        for name in ('final', 'override', 'dataclass_transform')
    },
    # Printers that write to the process's real output, past the sandbox's print()
    'pprint.pprint': (_PRINTER, 'use print(pprint.pformat(x)) instead'),
    'pprint.pp': (_PRINTER, 'use print(pprint.pformat(x, sort_dicts=False)) instead'),
    'pprint.PrettyPrinter.pprint': (_PRINTER, 'use print(printer.pformat(x)) instead'),
    'calendar.prmonth': (_PRINTER, "use print(calendar.month(year, month), end='') instead"),
    'calendar.prcal': (_PRINTER, "use print(calendar.calendar(year), end='') instead"),
    'calendar.TextCalendar.prmonth': (_PRINTER, "use print(cal.formatmonth(year, month), end='') instead"),
    'calendar.TextCalendar.prweek': (_PRINTER, "use print(cal.formatweek(week, width), end='') instead"),
    'calendar.TextCalendar.pryear': (_PRINTER, "use print(cal.formatyear(year), end='') instead"),
    'typing.reveal_type': (
        "it writes to the process's real standard error, past the sandbox",
        'use print(type(x)) instead (reveal_type(x) also returns x; print returns None)',
    ),
    # Its origin is Python's type, the class that creates classes (typing.get_origin, a base class, .mro)
    'typing.Type': (
        "an alias of Python's type, the class that creates classes",
        'annotate with type instead (cls: type), or leave the annotation out',
    ),
}

# The withheld mutable objects themselves: refused by identity wherever they are
# reached (a class attribute through an instance too), not only by name.
_SHARED_OBJECT_NAMES = (
    'hashlib.algorithms_available',
    'hashlib.algorithms_guaranteed',
    'decimal.DefaultContext',
    'decimal.BasicContext',
    'decimal.ExtendedContext',
    'textwrap.TextWrapper.unicode_whitespace_trans',
    'calendar.HTMLCalendar.cssclasses',
    'calendar.HTMLCalendar.cssclasses_weekday_head',
)


# Withheld methods: refused by identity wherever they are read, on any class that inherits them and through an
# instance (a bound method is matched by its function)
_WITHHELD_FUNCTION_NAMES = (
    'abc.ABCMeta.register',
    'pprint.PrettyPrinter.pprint',
    'calendar.TextCalendar.prmonth',
    'calendar.TextCalendar.prweek',
    'calendar.TextCalendar.pryear',
    'collections.UserString.format',
    'collections.UserString.format_map',
)


def _find_objects(dotted_names: tuple) -> Dict[int, tuple]:
    """Map id() to (object, its dotted names) for each named object this Python has."""
    found: Dict[int, tuple] = {}
    for full in dotted_names:
        module, *path = full.split('.')
        value: Any = importlib.import_module(module)
        try:
            for part in path:
                value = getattr(value, part)
        except AttributeError:
            continue
        # One object can carry two names (calendar's two CSS class lists are one list)
        found.setdefault(id(value), (value, []))[1].append(full)
    return found


_SHARED_OBJECTS = _find_objects(_SHARED_OBJECT_NAMES)
_WITHHELD_FUNCTIONS = _find_objects(_WITHHELD_FUNCTION_NAMES)

# Every name in _WITHHELD, refused by identity wherever it is reached, not only when read straight off its own
# module: a forwarding object (typing.Annotated[module, ...], a types.GenericAlias, ...) that is not itself a
# module escapes the module name-allowlist check in _guarded_getattr, but still hands out the very same object.
_WITHHELD_BY_NAME = _find_objects(tuple(_WITHHELD))


def _safe_deepcopy(x: Any, memo: Any = None, _nil: Any = []) -> Any:  # noqa: B006 - copy.deepcopy's own signature
    """``copy.deepcopy``, with a memo of its own: a memo the script passes (positional, keyword, through
    ``functools.partial``, or a dict subclass with its own ``get``/``__setitem__``) is never handed to the real
    ``copy.deepcopy``, so it is never filled with the objects met while copying (#4302): memoization within one
    call still works (deepcopy still needs some memo to track self-references), it is only never the script's.
    """
    return copy.deepcopy(x, {})


_safe_deepcopy.__name__ = _safe_deepcopy.__qualname__ = 'deepcopy'

# re.DEBUG (128): the sandbox already withholds the name (it is not on re's list in _MODULE_NAMES), but a script
# that spells the same bit as a plain int, or as re.RegexFlag(128), reaches it anyway and re prints the pattern's
# parse tree to the process's real stdout past the sandbox's print(). Refused by the flags value itself, in every
# re function that takes one, not only when the name re.DEBUG is read.
_RE_DEBUG_BIT = 128
_RE_DEBUG_REFUSED = (
    "'re.DEBUG' is not available in the sandbox (it prints the pattern's parse tree to the process's real "
    'standard output, past the sandbox); compile the pattern without that flag instead.'
)


def _re_wrapper(real: Callable) -> Callable:
    """*real* (one of the ``re`` module's functions that takes ``flags``), refusing the DEBUG bit by its value."""
    signature = inspect.signature(real)

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        # bind_partial raising means this call does not fit *real*'s own signature either, so it would raise the
        # same TypeError from *real* regardless; re-raising here instead of calling *real* never changes that
        # outcome, and never calls *real* with a flags value this wrapper could not inspect.
        bound = signature.bind_partial(*args, **kwargs)
        flags = bound.arguments.get('flags', 0)
        if isinstance(flags, int) and flags & _RE_DEBUG_BIT:
            raise AttributeError(_RE_DEBUG_REFUSED)
        return real(*args, **kwargs)

    wrapper.__name__ = wrapper.__qualname__ = real.__name__
    return wrapper


class _SandboxTemplate(string.Template):
    """``string.Template``, refusing a subclass whose ``flags`` sets the DEBUG bit (#4303, a sibling route).

    Subclassing is ``Template``'s own documented hook for a custom match pattern: creating the subclass itself
    calls ``Template.__init_subclass__``, which compiles the pattern with ``cls.flags`` right there, through the
    real ``re.compile`` (``string``'s own, imported once at its own module's load, never the wrapped one in
    ``_MODULE_ATTR_OVERRIDES`` above) — so the DEBUG bit must be refused here, before that call ever runs.
    """

    def __init_subclass__(cls, **kwargs: Any) -> None:
        flags = getattr(cls, 'flags', 0)
        if isinstance(flags, int) and flags & _RE_DEBUG_BIT:
            raise AttributeError(_RE_DEBUG_REFUSED)
        super().__init_subclass__(**kwargs)


_SandboxTemplate.__name__ = _SandboxTemplate.__qualname__ = 'Template'
_SandboxTemplate.__module__ = 'string'

# A module attribute the sandbox hands the script a safe replacement for, instead of the real one: keyed by the
# module's own name and the attribute, checked wherever the value is read (an attribute, or `from <module> import
# <name>`), so a substitute is handed out exactly where the real object would otherwise have been.
_MODULE_ATTR_OVERRIDES: Dict[tuple, tuple] = {
    ('copy', 'deepcopy'): (copy.deepcopy, _safe_deepcopy),
    ('string', 'Template'): (string.Template, _SandboxTemplate),
}
_MODULE_ATTR_OVERRIDES.update(
    {
        ('re', name): (getattr(re, name), _re_wrapper(getattr(re, name)))
        for name in ('compile', 'match', 'search', 'fullmatch', 'findall', 'finditer', 'split', 'sub', 'subn')
    }
)

# str.format/format_map reached through a proxy (super(), collections.UserString, typing.Annotated[str, ...], a
# types.GenericAlias, a class wrapped by functools.cache/lru_cache, ...) resolve, one way or another, to this very
# function: RestrictedPython's safer_getattr only refuses the two when the receiver it is given is itself a str (or
# a str subclass), so a proxy whose own type is not a str escapes it even though the call still runs on a str.
_STR_FORMAT_FUNCS = {'format': str.format, 'format_map': str.format_map}
_STR_FORMAT_UNSAFE = 'Using the format*() methods of `str` is not safe'


def _is_str_format_method(found: Any, name: str) -> bool:
    """Whether *found* (read under *name*) is str's format/format_map, bound or not, of a str the script did not pick.

    Bound through a proxy (super(), an instance whose class forwards unknown attributes to a str it wraps), *found*
    is a fresh built-in bound method each read, matched by its ``__self__`` (the str it is bound to) and its name,
    not by identity. Read unbound (a module, typing.Annotated[str, ...], a types.GenericAlias, a class wrapped by
    functools.cache or lru_cache), it is the very same method object every time: matched by identity instead.
    """
    real = _STR_FORMAT_FUNCS.get(name)
    if real is None:
        return False
    if isinstance(getattr(found, '__self__', None), str) and getattr(found, '__name__', None) == name:
        return True
    return getattr(found, '__func__', found) is real


# A class's mro() hands out its bases, the library classes the sandbox stands in for among them;
# type's own mro takes any class
_MRO_REFUSED = (
    "'mro' is not available in the sandbox (it hands out the class's bases); use isinstance or issubclass instead."
)
_TYPE_MRO = vars(type)['mro']


def _not_available(full_name: str) -> str:
    """The one-sentence refusal for a module name the sandbox does not offer."""
    what, instead = _WITHHELD.get(full_name, (None, None))
    text = f"'{full_name}' is not available in the sandbox"
    if what:
        text += f' ({what})'
    if instead:
        text += f'; {instead}'
    return text + '.'


_BUILTINS_DICT = vars(builtins)


# ── Extra builtins added on top of RestrictedPython's safe_builtins ───────
# safe_builtins is intentionally minimal (no dict, list, enumerate, etc.).
# These are non-dangerous builtins agents need for everyday data work. The
# ones that copy or walk a value are built for each run (_run_builtins); a
# bytes or bytearray holds no object, so those two are Python's own.
_EXTRA_SAFE_BUILTINS = frozenset(
    {
        'ascii',
        'bin',
        'bytearray',
        'bytes',
        'format',
        'hasattr',
        'object',
        'print',
        'super',
    }
)

# ── The sandbox's type() ───────────────────────────────────────────────────
# One argument only: type(x) returns x's type as Python's does. Creating a
# class with type(name, bases, dict) is refused. type() of a class gives the
# run's one-argument type, never a class that creates classes, so
# type(int) is type still holds. isinstance(x, type) and issubclass(c, type)
# still ask about real classes. For a value of a type the run has its own class
# for (list, dict, ...), it gives that class, so type(x) is list still holds.
_TYPE_ONE_ARGUMENT = (
    'type() takes one argument in the sandbox; to define a class use a class statement, '
    'collections.namedtuple or typing.NamedTuple instead.'
)
_CLASS_THAT_CREATES_CLASSES = (
    'A class that creates classes is not available in the sandbox; use a class statement instead.'
)


def _is_metaclass(value: Any) -> bool:
    """Whether *value* is a class whose instances are classes (type and its subclasses)."""
    return isinstance(value, type) and issubclass(value, type)


class _OneArgumentTypeMeta(type):
    """Lets ``isinstance(x, type)`` and ``issubclass(c, type)`` in a script ask about real classes."""

    def __instancecheck__(cls, obj: Any) -> bool:
        return isinstance(obj, type)

    def __subclasscheck__(cls, sub: Any) -> bool:
        # The sandbox's type (or a class derived from it) counts as type; anything else asks the builtin
        return type.__subclasscheck__(cls, sub) or issubclass(sub, type)


class _OneArgumentType(metaclass=_OneArgumentTypeMeta):
    """The sandbox's ``type``: ``type(x)`` only. Each run uses its own subclass of it (``_run_type``)."""

    # The run's own type, and its classes for Python's types by id() of the type
    _sandbox_type: Any
    _sandbox_types: Dict[int, tuple]

    def __new__(cls, *args: Any, **kwargs: Any) -> Any:
        if len(args) != 1 or kwargs:
            raise TypeError(_TYPE_ONE_ARGUMENT)
        found = type(args[0])
        if _is_metaclass(found):
            return cls._sandbox_type
        stand_in = cls._sandbox_types.get(id(found))
        return stand_in[1] if stand_in is not None and stand_in[0] is found else found


def _run_type(types: Dict[int, tuple]) -> type:
    """A run's ``type``; *types* maps id() of each of Python's types the run has its own class for to (it, the class)."""
    run_type = _OneArgumentTypeMeta(
        'type', (_OneArgumentType,), {'__module__': 'builtins', '__qualname__': 'type', '_sandbox_types': types}
    )
    run_type._sandbox_type = run_type
    return run_type


# ── A run's own list, dict, tuple, ... ─────────────────────────────────────
# Python's own iterate in C, past the iteration guard. The run's class of the
# same name is a plain subclass of Python's: a call reads its arguments through
# the run's guard and gives a value of Python's own class, and a class the
# script derives from it gets its arguments the same way. The run's isinstance
# and issubclass take it for Python's class.
_BUILT_BY_INIT = (list, set, dict)  # their __new__ ignores the arguments; __init__ fills the value


def _stand_in(real: type, arguments: Callable) -> type:
    """The run's class for *real*: a call hands its arguments to *real* once *arguments* has read them."""
    by_init = real in _BUILT_BY_INIT

    def __new__(cls: type, *args: Any, **kwargs: Any) -> Any:
        if cls is stand_in:
            args, kwargs = arguments(args, kwargs)
            return real(*args, **kwargs)
        if by_init:
            return real.__new__(cls)
        args, kwargs = arguments(args, kwargs)
        return real.__new__(cls, *args, **kwargs)

    def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
        args, kwargs = arguments(args, kwargs)
        real.__init__(self, *args, **kwargs)

    namespace = {
        '__module__': real.__module__,
        '__qualname__': real.__qualname__,
        '__new__': __new__,
        '_sandbox_real': real,
    }
    if by_init:
        namespace['__init__'] = __init__
    stand_in = type(real.__name__, (real,), namespace)
    return stand_in


def _real_classes(classinfo: Any, reals: Dict[int, tuple]) -> Any:
    """*classinfo* of isinstance or issubclass with each of the run's classes as Python's, in a tuple or union too."""
    found = reals.get(id(classinfo))
    if found is not None and found[0] is classinfo:
        return found[1]
    if isinstance(classinfo, type):
        return classinfo
    if isinstance(classinfo, tuple):
        return tuple(_real_classes(item, reals) for item in classinfo)
    if isinstance(classinfo, UnionType) or typing.get_origin(classinfo) is typing.Union:
        return tuple(_real_classes(item, reals) for item in typing.get_args(classinfo))
    return classinfo


# ── The sandbox's enum classes ─────────────────────────────────────────────
# enum.Enum('E', names) builds a class from data, so a member name could be one
# a class statement in the sandbox may not hold (a name starting with '_', a
# special method among them). The script gets the enum module's six classes
# without members as subclasses whose metaclass reads those names once, as
# plain strings, and refuses one that starts with '_'.
_ENUM_UNDERSCORE = (
    "An enum member name starting with '_' is not available in the sandbox ({!r}); "
    'start each member name with a letter instead.'
)


def _enum_member_name(name: Any) -> Any:
    """A member name as the plain str it is (a str subclass is copied); refused when it starts with '_'."""
    if not isinstance(name, str):
        return name
    plain = str.__str__(name)
    if plain.startswith('_'):
        raise ValueError(_ENUM_UNDERSCORE.format(plain))
    return plain


def _enum_member_names(names: Any) -> Any:
    """The functional API's *names*, read once into the list ``EnumType._create_`` would read them as."""
    if names is None:
        return None
    if isinstance(names, str):
        names = names.replace(',', ' ').split()
    if isinstance(names, (tuple, list)) and names and isinstance(names[0], str):
        return [_enum_member_name(name) for name in names]
    pairs = []
    for item in names:
        if isinstance(item, str):
            pairs.append((_enum_member_name(item), names[item]))
        else:
            name, value = item
            pairs.append((_enum_member_name(name), value))
    return pairs


class _ScriptEnumType(enum.EnumType):
    """The metaclass of the sandbox's Enum, ReprEnum, IntEnum, StrEnum, Flag and IntFlag, and of enums built on them.

    An enum built on one of the six (a class statement or a call) is built on the enum module's own class, and on
    Python's own type for a mixin of the run's (``class P(tuple, enum.Enum)``, ``type=tuple``), so it behaves as
    there (a ReprEnum or tuple mixin included) and keeps this metaclass. The run's isinstance and issubclass take
    each of the six for the enum module's own class.
    """

    def __new__(mcs, name: str, bases: tuple, namespace: Any, **kwargs: Any) -> Any:
        bases = tuple(vars(base).get('_sandbox_real', base) for base in bases)
        return super().__new__(mcs, name, bases, namespace, **kwargs)

    def _create_(cls, class_name: Any, names: Any, *, module: Any = None, **kwargs: Any) -> Any:
        # The module is named here: the enum module takes it from two frames up, which with this override is enum itself
        module = _SCRIPT_MODULE if module is None else module
        return super()._create_(class_name, _enum_member_names(names), module=module, **kwargs)


def _enum_stand_ins() -> Dict[int, tuple]:
    """Map id() of each enum class without members to (that class, the sandbox's subclass of it)."""
    found: Dict[int, tuple] = {}
    for real in (enum.Enum, enum.ReprEnum, enum.IntEnum, enum.StrEnum, enum.Flag, enum.IntFlag):
        # Not an enum built by the enum module (which refuses a ReprEnum without a data type): a plain subclass that
        # only stands for the class; every enum built on it is built on *real* (see _ScriptEnumType.__new__)
        namespace = {'__module__': real.__module__, '__qualname__': real.__qualname__, '_sandbox_real': real}
        found[id(real)] = (real, type.__new__(_ScriptEnumType, real.__name__, (real,), namespace))
    return found


_ENUM_STAND_INS = _enum_stand_ins()


_INPLACE_OPS = {
    '+=': operator.iadd,
    '-=': operator.isub,
    '*=': operator.imul,
    '/=': operator.itruediv,
    '%=': operator.imod,
    '**=': operator.ipow,
    '<<=': operator.ilshift,
    '>>=': operator.irshift,
    '|=': operator.ior,
    '^=': operator.ixor,
    '&=': operator.iand,
    '//=': operator.ifloordiv,
    '@=': operator.imatmul,
}

# The same operators as plain binary operations: a new value, nothing changed in place
_BINARY_OPS = {
    '+=': operator.add,
    '-=': operator.sub,
    '*=': operator.mul,
    '/=': operator.truediv,
    '%=': operator.mod,
    '**=': operator.pow,
    '<<=': operator.lshift,
    '>>=': operator.rshift,
    '|=': operator.or_,
    '^=': operator.xor,
    '&=': operator.and_,
    '//=': operator.floordiv,
    '@=': operator.matmul,
}

# The method a type defines when the operator changes its value in place
_INPLACE_METHODS = {
    '+=': '__iadd__',
    '-=': '__isub__',
    '*=': '__imul__',
    '/=': '__itruediv__',
    '%=': '__imod__',
    '**=': '__ipow__',
    '<<=': '__ilshift__',
    '>>=': '__irshift__',
    '|=': '__ior__',
    '^=': '__ixor__',
    '&=': '__iand__',
    '//=': '__ifloordiv__',
    '@=': '__imatmul__',
}

# A plain (never in-place) binary operator: RestrictedPython's own transform never wraps one (see _guarded_binop),
# so the AST transform below names it by the same key _BINARY_OPS already uses for the plain form of each operator.
_BINOP_TYPE_TO_KEY = {
    ast.Add: '+=',
    ast.Sub: '-=',
    ast.Mult: '*=',
    ast.Div: '/=',
    ast.Mod: '%=',
    ast.Pow: '**=',
    ast.LShift: '<<=',
    ast.RShift: '>>=',
    ast.BitOr: '|=',
    ast.BitXor: '^=',
    ast.BitAnd: '&=',
    ast.FloorDiv: '//=',
    ast.MatMult: '@=',
}

# ── Objects the script did not create ──────────────────────────────────────
# Each run remembers the values the script reaches from outside itself: from a
# module, from a class it did not define (also when seen through an instance),
# or from a value already reached that way, by attribute, item, iteration or
# import. The write guard (item and attribute assignment) and the in-place
# operators refuse to change them, as they refuse the withheld shared objects.
# Classes the script defines carry its module name.
_SCRIPT_MODULE = '<agent_script>'
_SCALARS = (type(None), bool, int, float, complex, str, bytes)
# Values no write or in-place operator can change: not remembered, so a loop over methods keeps no garbage
_UNREMEMBERED = _SCALARS + (FunctionType, BuiltinFunctionType, MethodType, MethodWrapperType, type, ModuleType)
_NOT_THE_SCRIPTS = (
    'an object the script did not create is not available in the sandbox; '
    'make a copy with copy.deepcopy(x) (import copy) and change that instead.'
)
# A module or a class is not copied by copy.deepcopy, so its refusal says to make a value instead
_NOT_THE_SCRIPTS_MODULE_OR_CLASS = (
    'Changing a module, or a class the script did not define, is not available in the sandbox; '
    'make a value of your own instead, such as a dict.'
)
# A value no lookup returns (None included): a missing entry, name or item
_UNRECORDED = object()


class SandboxRefusal(Exception):
    """An item or iteration value the sandbox refuses; not a missing key or index, so lookup handlers do not hide it."""


def _import_allowed(name: str, granted: FrozenSet[str]) -> bool:
    """Whether the script may import *name*: a default module, a listed submodule, or a call's extra module."""
    return name in _MODULE_NAMES or name.split('.')[0] in granted


def _module_allowed(module: ModuleType, granted: FrozenSet[str], parent: Any = None, attr: str = '') -> bool:
    """Whether *module* is one the script may import itself (reached as *parent*.*attr*, when given)."""
    if module is builtins:
        return False
    name = getattr(module, '__name__', None)
    if isinstance(name, str) and sys.modules.get(name) is module and _import_allowed(name, granted):
        return True
    # A submodule a module carries under another name (os.path), when that dotted name is allowed
    if isinstance(parent, ModuleType):
        alias = f'{getattr(parent, "__name__", "")}.{attr}'
        return sys.modules.get(alias) is module and _import_allowed(alias, granted)
    return False


def _checked(
    value: Any,
    granted: FrozenSet[str],
    error: type,
    parent: Any = None,
    attr: str = '',
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """Return *value*, or raise *error* for the builtins, a module the script may not import, a withheld shared object
    or method, a class's mro(), or a metaclass.

    A module that passes is admitted for the run, so the attribute guard accepts it as a receiver. An enum class
    without members is returned as the sandbox's subclass of it.
    """
    if value is builtins or value is _BUILTINS_DICT:
        raise error('The builtins are not available in the sandbox')
    if isinstance(value, ModuleType):
        # A module this run already admitted (imported, or checked as os.path) passes wherever it is read again
        known = admitted is not None and admitted.get(id(value)) is value
        if not known and not _module_allowed(value, granted, parent, attr):
            raise error(f"Module '{getattr(value, '__name__', '?')}' is not available in the sandbox")
        if admitted is not None:
            admitted[id(value)] = value
    shared = _SHARED_OBJECTS.get(id(value))
    if shared is not None and shared[0] is value:
        names = shared[1]
        raise error(_not_available(next((n for n in names if n.rsplit('.', 1)[1] == attr), names[0])))
    withheld_name = _WITHHELD_BY_NAME.get(id(value))
    if withheld_name is not None and withheld_name[0] is value:
        names = withheld_name[1]
        raise error(_not_available(next((n for n in names if n.rsplit('.', 1)[-1] == attr), names[0])))
    module_name = getattr(parent, '__name__', None) if isinstance(parent, ModuleType) else None
    override = _MODULE_ATTR_OVERRIDES.get((module_name, attr))
    if override is not None and value is override[0]:
        return override[1]
    if _is_metaclass(value):
        raise error(_CLASS_THAT_CREATES_CLASSES)
    function = value.__func__ if isinstance(value, MethodType) else value
    withheld = _WITHHELD_FUNCTIONS.get(id(function))
    if withheld is not None and withheld[0] is function:
        raise error(_not_available(withheld[1][0]))
    if value is _TYPE_MRO or (
        type(value) is BuiltinFunctionType and value.__name__ == 'mro' and isinstance(value.__self__, type)
    ):
        raise error(_MRO_REFUSED)
    stand_in = _ENUM_STAND_INS.get(id(value))
    if stand_in is not None and stand_in[0] is value:
        return stand_in[1]
    return value


def _not_the_scripts(value: Any, foreign: Dict[int, Any] | None) -> bool:
    """Whether *value* is a withheld shared object or one the script reached from outside itself."""
    shared = _SHARED_OBJECTS.get(id(value))
    if shared is not None and shared[0] is value:
        return True
    return foreign is not None and foreign.get(id(value), _UNRECORDED) is value


_MAX_FOREIGN_PER_RUN = 100_000  # bounds the host process's own per-run registry of values reached from outside
# the script (a review of #4428, 2026-12-16): unlike the warning buffer above, this registry cannot just stop
# growing past some limit and keep going — a value this function never recorded as foreign is later treated as
# the script's own, so its mutation would not be refused. A script whose fixed working set keeps colliding with
# an unguarded operator (every "a + b" on a foreign operand makes a brand-new result object, remembered whole
# when its type is not recognised) can otherwise grow this registry once per loop iteration, unbounded by
# anything but the run's timeout. Refusing the run once the budget is spent, rather than silently admitting
# values past it, keeps that failure mode closed instead of open.


def _remember(value: Any, foreign: Dict[int, Any] | None) -> None:
    """Remember a non-scalar *value* as reached from outside the script (kept alive for the run).

    Refuses instead of silently dropping a value past the per-run budget: a value this never records stays
    unmarked, and an unmarked value is later treated as the script's own.
    """
    if foreign is not None and not isinstance(value, _UNREMEMBERED):
        if len(foreign) >= _MAX_FOREIGN_PER_RUN and id(value) not in foreign:
            raise SandboxRefusal('Too many values reached from outside the script in this run')
        foreign[id(value)] = value


def _held_outside_script(obj: Any, name: str, value: Any, foreign: Dict[int, Any]) -> bool:
    """Whether *obj*.*name* (= *value*) is held outside the script.

    It is when *obj* is a module or a value already from outside, or when the
    attribute is that very object in the namespace of a class the script did not
    define (a shared class attribute, also seen through an instance). A value a
    descriptor builds from the instance's own data (an Enum member's value, a
    partial's args, an exception's args) is not.
    """
    if isinstance(obj, ModuleType) or _not_the_scripts(obj, foreign):
        return True
    if not isinstance(obj, type):
        try:
            if name in vars(obj):
                return False  # the instance's own attribute
        except TypeError:
            pass
    for klass in getattr(obj if isinstance(obj, type) else type(obj), '__mro__', ()):
        held = vars(klass)
        if name in held:
            return held[name] is value and getattr(klass, '__module__', None) != _SCRIPT_MODULE
    return False


_ANNOTATED_ALIAS = type(typing.Annotated[int, 0])  # typing's own wrapper type for Annotated[...], stable since 3.9


def _alias_origin(obj: Any) -> Any:
    """What *obj* forwards an unknown attribute read to, or ``None`` if it is not a recognized wrapper of that kind.

    ``typing.get_origin`` only returns non-``None`` for the specific generic-alias-like shapes it recognizes (a
    ``types.GenericAlias``, ...) and, for ``typing.Annotated[X, ...]``, deliberately returns ``Annotated`` itself
    (its own documented asymmetry), not ``X`` — ``Annotated``'s wrapped value is read directly off ``__origin__``
    instead. *obj* is matched by its exact type (``_ANNOTATED_ALIAS``), never by probing it for a ``__metadata__``
    attribute: that probe ran through the ordinary attribute protocol on every non-module receiver this guard
    saw, which calls an object's own ``__getattr__`` even to read an attribute it already has, every time, not
    only for an Annotated alias (CodeRabbit review of PR #4400, 2026-12-16).
    """
    if type(obj) is _ANNOTATED_ALIAS:
        return obj.__origin__
    return typing.get_origin(obj)


_FORWARD_CHASE_LIMIT = 5


def _forwarded_module(obj: Any) -> ModuleType | None:
    """The module *obj* forwards attribute reads to, if any (chased through a short chain of such wrappers).

    A chain that is still an unresolved wrapper once the limit is reached raises instead of falling through as
    "not a forwarder": the caller skips the module name-list and admitted check for anything this returns as
    ``None``, so a chain merely too deep to fully chase must never be treated as an ordinary, unguarded object
    — it can still forward to a module past the limit, through the wrapper's own attribute protocol, with no
    guard on the way (CodeRabbit review of PR #4400, 2026-12-16).
    """
    seen = 0
    origin = _alias_origin(obj)
    while origin is not None and not isinstance(origin, ModuleType) and seen < _FORWARD_CHASE_LIMIT:
        origin = _alias_origin(origin)
        seen += 1
    if origin is not None and not isinstance(origin, ModuleType):
        raise AttributeError('A wrapper chain this deep cannot be checked in the sandbox')
    return origin if isinstance(origin, ModuleType) else None


def _guarded_getattr(
    obj: Any,
    name: str,
    default: Any = None,
    *,
    granted: FrozenSet[str] = frozenset(),
    foreign: Dict[int, Any] | None = None,
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """RestrictedPython's attribute guard, plus each default module's name list and the module/builtins check.

    The receiver is checked too, so a module or the builtins dict that reached the script some other way (a call,
    a loop) cannot be used: a module receiver must be one this run admitted or one the script may import. A
    wrapper that forwards to a module (``typing.Annotated[module, ...]``, a ``types.GenericAlias`` over a module)
    is not itself a module, but gets the same name-list check as reading the module directly: otherwise a script
    reaches, through the wrapper, a name the module's own list refuses or never listed at all.
    """
    if obj is _BUILTINS_DICT:
        raise AttributeError('The builtins are not available in the sandbox')
    module = obj if isinstance(obj, ModuleType) else _forwarded_module(obj)
    if module is not None:
        if admitted is not None and admitted.get(id(module)) is not module:
            if not _module_allowed(module, granted):
                raise AttributeError(f"Module '{getattr(module, '__name__', '?')}' is not available in the sandbox")
            admitted[id(module)] = module
        allowed = _MODULE_NAMES.get(getattr(module, '__name__', None))
        if allowed is not None and name not in allowed:
            raise AttributeError(_not_available(f'{module.__name__}.{name}'))
        # A name a module lacks raises (a listed name this Python does not have, too); it never reads as None
        found = safer_getattr_raise(obj, name)
    else:
        found = safer_getattr(obj, name, default)
    if _is_str_format_method(found, name):
        raise NotImplementedError(_STR_FORMAT_UNSAFE)
    value = _checked(found, granted, AttributeError, module if module is not None else obj, name, admitted)
    if foreign is not None and not isinstance(value, _UNREMEMBERED) and _held_outside_script(obj, name, value, foreign):
        _remember(value, foreign)
    return value


def _guarded_getitem(
    obj: Any,
    key: Any,
    *,
    granted: FrozenSet[str] = frozenset(),
    foreign: Dict[int, Any] | None = None,
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """Subscript access (RestrictedPython requires this guard), with the module/builtins check on the item.

    A refusal is a SandboxRefusal, so ``except KeyError`` does not take it for a missing key. A slice of a list
    or tuple from outside the script is a new value, the script's own, but its items are not: each gets the item
    check and is remembered. A slice of anything else from outside is remembered itself.
    """
    if obj is _BUILTINS_DICT:
        raise SandboxRefusal('The builtins are not available in the sandbox')
    value = _checked(obj[key], granted, SandboxRefusal, admitted=admitted)
    if _not_the_scripts(obj, foreign) or (isinstance(obj, type) and getattr(obj, '__module__', None) != _SCRIPT_MODULE):
        if isinstance(key, slice) and type(value) in (list, tuple):
            for item in value:
                _outside_item(item, granted, foreign, admitted)
        else:
            _remember(value, foreign)
    return value


def _outside_item(
    item: Any, granted: FrozenSet[str], foreign: Dict[int, Any] | None, admitted: Dict[int, ModuleType] | None
) -> Any:
    """An item of a value from outside the script: it gets the item check, and the value checked is remembered."""
    item = _checked(item, granted, SandboxRefusal, admitted=admitted)
    _remember(item, foreign)
    return item


def _remembering(
    iterator: Any, granted: FrozenSet[str], foreign: Dict[int, Any], admitted: Dict[int, ModuleType] | None
) -> Any:
    """Advance *iterator*, made from a value outside the script: each item goes through the item check and is remembered.

    The iterator is advanced with ``next`` and never handed to ``iter`` again, so an iterator that counts or acts in
    its ``__iter__`` sees exactly the one call it saw before the sandbox checked its items.
    """
    while True:
        try:
            item = next(iterator)
        except StopIteration:
            return
        # Outside the handler: a check that refuses is the script's error, never an end of the iteration
        yield _outside_item(item, granted, foreign, admitted)


def _guarded_getiter(
    ob: Any,
    *,
    granted: FrozenSet[str] = frozenset(),
    foreign: Dict[int, Any] | None = None,
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """Iteration (and unpacking): the items of a value from outside the script get the same check as an item read."""
    if ob is _BUILTINS_DICT:
        raise SandboxRefusal('The builtins are not available in the sandbox')
    ob = default_guarded_getiter(ob)
    if not _not_the_scripts(ob, foreign):
        return ob
    # The iterator is made here, so a value that cannot be iterated fails where the script iterates it (a generator
    # expression included), not when the generator is first consumed. The item checks stay lazy.
    return _remembering(iter(ob), granted, foreign, admitted)


class _Delegate:
    """
    What ``yield from`` delegates to when the value is from outside the script.

    Each item it yields, and what it returns, gets the item check and is remembered. ``send``, ``throw`` and
    ``close`` reach the iterator as they do without the sandbox.
    """

    def __init__(self, iterator: Any, check: Callable[[Any], Any]) -> None:
        self._iterator, self._check = iterator, check

    def __iter__(self) -> '_Delegate':
        return self

    def __next__(self) -> Any:
        return self._advance(next, self._iterator)

    def send(self, value: Any) -> Any:
        return self._advance(self._iterator.send, value)

    def __getattr__(self, name: str) -> Any:
        # ``yield from`` looks ``throw`` up when an exception is thrown in, not when it starts. Only when the iterator
        # has one then: without the attribute, ``yield from`` raises the exception itself
        if name != 'throw':
            raise AttributeError(name)
        return functools.partial(self._advance, self._iterator.throw)

    def close(self) -> None:
        close = getattr(self._iterator, 'close', None)
        if close is not None:
            close()

    def _advance(self, step: Callable, *args: Any) -> Any:
        try:
            item = step(*args)
        except StopIteration as stop:
            returned = stop.value
        else:
            return self._check(item)
        # Outside the handler: a check that refuses is the script's error, never an end of the iteration
        raise StopIteration(self._check(returned))


def _guarded_delegate(
    ob: Any,
    *,
    granted: FrozenSet[str] = frozenset(),
    foreign: Dict[int, Any] | None = None,
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """``yield from``: a value from outside the script is delegated to through the item check."""
    if ob is _BUILTINS_DICT:
        raise SandboxRefusal('The builtins are not available in the sandbox')
    ob = default_guarded_getiter(ob)
    if not _not_the_scripts(ob, foreign):
        return ob
    check = functools.partial(_outside_item, granted=granted, foreign=foreign, admitted=admitted)
    return _Delegate(iter(ob), check)


def _mark_result_items(
    result: Any, granted: FrozenSet[str], foreign: Dict[int, Any] | None, admitted: Dict[int, ModuleType] | None
) -> None:
    """*result* came from an operation on a value from outside the script (a binary operator, sum()'s own +): its
    top-level container is new, the script's own, but when the operation can pull an operand's nested contents into
    it (concatenation, union, a reduction), those contents are aliases of the operand's, not new values. Each item
    gets the item check and is remembered, exactly as a slice of a foreign list or tuple already is (_guarded_getitem).
    """
    if type(result) is dict:
        for key, value in result.items():
            _outside_item(key, granted, foreign, admitted)
            _outside_item(value, granted, foreign, admitted)
    elif type(result) in (list, tuple, set, frozenset):
        for item in result:
            _outside_item(item, granted, foreign, admitted)


def _guarded_binop(
    op: str,
    x: Any,
    y: Any,
    *,
    granted: FrozenSet[str] = frozenset(),
    foreign: Dict[int, Any] | None = None,
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """``x <op> y``: a binary operator, which RestrictedPython's own transform never wraps (CPython's BINARY_OP
    opcode calls ``type(x).__add__`` and friends directly in C, past every attribute/item guard; see #4304). *op*
    is one of _BINARY_OPS's own keys (the plain form of an augmented-assignment operator).

    Each operand that is foreign contributes its own top-level items to the result by alias (concatenation,
    union): those get the item check, exactly as a slice of a foreign list already does (marking the result's
    own items instead would also catch the other, script-owned operand's). Only an item the operator actually
    carries into the result is checked: one a repetition by zero, a set difference or intersection, or a dict
    union's overridden key drops never reaches the script, so it must not be refused for merely sitting in the
    foreign operand (a review of #4428 found ``h.MODS * 0``, discarding a withheld module, refused all the same).
    An operand of a type this does not recognise (one that overrides the operator itself, such as UserList or
    OrderedDict) is not walked this way; the whole result is remembered instead, since its shape is not known here.

    For a dict union, a key the operator carries over keeps its own identity in the result even where the other
    operand's value for it wins (CPython's own union/update semantics never replace a surviving key's object,
    only its paired value), so the key gets the check whenever it survives, independently of whether its paired
    value does too; checking it only when the value also happened to survive let a foreign key that outlived its
    own value through an override go unchecked (a review of #4428). Survival, for a key as for a list/tuple/set/
    frozenset item below, is by identity, not by the operand's own ``==``: the operator either carries an
    operand's exact object into the result or it does not, so an object's own, possibly overridden, equality
    must not decide whether it gets the check — a right-hand key merely equal to a left-hand one that wins the
    union (CPython keeps the left object, only the value comes from the right) is never itself in the result,
    but ``key in result`` would still say it is (a review of #4428).

    The value's own survival is checked independently of the key's, not nested inside it, and across the whole
    result rather than only under the key the operand itself paired it with: a dict union never moves a value
    from one key to another, but the exact same value object can legitimately sit under two different keys at
    once (the script aliased a foreign value out through an existing, already-documented gap — a method result
    such as ``.get()`` is not itself tracked — and placed that alias at a key of its own choosing in the other
    operand), so an operand's own value can resurface in the result under a key that is not the one it came in
    with. Checking only ``result[key]`` missed exactly that: a foreign operand's own value, discarded under its
    own key, that the OTHER operand (the script's own) happened to also hold, verbatim, under a different key
    (a third review of #4428). Looking the value up this way also needed a key lookup (``result[key]``), which
    can invoke that key's ``__hash__``/``__eq__`` again after the union itself already relied on them once to
    succeed; checking survival by identity against the result's own value set, as below, never hashes anything
    at all, so that concern no longer applies either.
    """
    if x is _BUILTINS_DICT or y is _BUILTINS_DICT:
        raise SandboxRefusal('The builtins are not available in the sandbox')
    result = _BINARY_OPS[op](x, y)
    for operand in (x, y):
        if not _not_the_scripts(operand, foreign):
            continue
        if type(operand) is dict and type(result) is dict:
            retained_keys = {id(k) for k in result}
            retained_values = {id(v) for v in result.values()}
            for key, value in operand.items():
                if id(key) in retained_keys:
                    _outside_item(key, granted, foreign, admitted)
                if id(value) in retained_values:
                    _outside_item(value, granted, foreign, admitted)
        elif type(operand) in (list, tuple, set, frozenset) and type(result) in (list, tuple, set, frozenset):
            retained = {id(r) for r in result}
            for item in operand:
                if id(item) in retained:
                    _outside_item(item, granted, foreign, admitted)
        else:
            _remember(result, foreign)
    return result


def _guarded_mapping_spread(
    source: Any,
    *,
    granted: FrozenSet[str] = frozenset(),
    foreign: Dict[int, Any] | None = None,
    admitted: Dict[int, ModuleType] | None = None,
) -> Any:
    """The value after ``**`` in a call or a dict literal (#4304): unlike ``*``, which iterates lazily through
    _getiter_, ``**`` merges a mapping by reading ``.keys()``/``__getitem__`` all at once, so a foreign mapping's
    keys and values are checked here, eagerly, before Python's own ``**`` merge ever runs on the result.

    Only a value with its own ``.keys()`` is read this way, the same as Python's own ``**``: native ``**`` refuses
    a plain list of pairs even though ``dict()`` itself would accept one (a review of #4428 found this guard
    reading such a foreign list where the script's own would already raise ``TypeError``).
    """
    if source is _BUILTINS_DICT:
        raise SandboxRefusal('The builtins are not available in the sandbox')
    if not _not_the_scripts(source, foreign):
        return source
    if not hasattr(source, 'keys'):
        raise TypeError(f"argument of type '{type(source).__name__}' is not a mapping")
    return {
        _outside_item(key, granted, foreign, admitted): _outside_item(value, granted, foreign, admitted)
        for key, value in dict(source).items()
    }


def _guarded_write(ob: Any, *, foreign: Dict[int, Any] | None = None) -> Any:
    """The write guard for item and attribute assignment and del: never an object the script did not create.

    That is a remembered or withheld shared object, a module, or a class the script did not define.
    """
    if isinstance(ob, ModuleType) or (isinstance(ob, type) and getattr(ob, '__module__', None) != _SCRIPT_MODULE):
        raise TypeError(_NOT_THE_SCRIPTS_MODULE_OR_CLASS)
    if _not_the_scripts(ob, foreign):
        raise TypeError('Changing ' + _NOT_THE_SCRIPTS)
    return full_write_guard(ob)


def _guarded_setattr(ob: Any, name: str, value: Any, *, foreign: Dict[int, Any] | None = None) -> None:
    """The setattr builtin, through the sandbox's write guard."""
    setattr(_guarded_write(ob, foreign=foreign), name, value)


def _guarded_delattr(ob: Any, name: str, *, foreign: Dict[int, Any] | None = None) -> None:
    """The delattr builtin, through the sandbox's write guard."""
    delattr(_guarded_write(ob, foreign=foreign), name)


def _apply(func: Any, /, *args: Any, **kwargs: Any) -> Any:
    """A call written with ``*`` or ``**``: RestrictedPython turns ``f(*a, **k)`` into ``_apply_(f, *a, **k)``.

    Python unpacks ``*a`` and ``**k`` before this runs; the AST transform wraps each in ``_getiter_``/``_getmapping_``
    first (#4304), so their items are already checked by the time this is called.
    """
    return func(*args, **kwargs)


def _named(function: Callable, name: str) -> Callable:
    """*function* under the builtin's *name*, as a traceback or repr() shows it."""
    function.__name__ = function.__qualname__ = name
    return function


class _Reversing:
    """Hands ``reversed()`` an iterator already made: Python's ``reversed`` returns what ``__reversed__`` returns."""

    def __init__(self, iterator: Any) -> None:
        self.iterator = iterator

    def __reversed__(self) -> Any:
        return self.iterator


def _calling(real: Callable, arguments: Callable) -> Callable:
    """The run's *real* function: it hands its arguments to *real* once *arguments* has read them."""

    def call(*args: Any, **kwargs: Any) -> Any:
        args, kwargs = arguments(args, kwargs)
        return real(*args, **kwargs)

    return _named(call, real.__name__)


def _run_builtins(granted: FrozenSet[str], foreign: Dict[int, Any], admitted: Dict[int, ModuleType]) -> Dict[str, Any]:
    """The builtins that copy or walk a value, made for one run, with its isinstance, issubclass, setattr, delattr and type.

    Python's own iterate in C, so the items of a value the script did not create would come out unchecked and
    unremembered, and the script could change them. These hand such a value to Python's builtin through the run's
    iteration guard instead. Each is a plain function or class of this run: nothing on it hands out the run's record.
    """

    def outside(value: Any) -> bool:
        return value is _BUILTINS_DICT or _not_the_scripts(value, foreign)

    def through(value: Any) -> Any:
        return _guarded_getiter(value, granted=granted, foreign=foreign, admitted=admitted)

    # How each builtin reads its arguments: (args, kwargs) -> (args, kwargs); a value the script made passes as it is
    def first(args: tuple, kwargs: dict) -> tuple:
        if args and outside(args[0]):
            args = (through(args[0]),) + args[1:]
        return args, kwargs

    def first_if_alone(args: tuple, kwargs: dict) -> tuple:
        # max, min, iter: the one-argument form iterates; max(a, b) and iter(callable, sentinel) do not
        return first(args, kwargs) if len(args) == 1 else (args, kwargs)

    def every(args: tuple, kwargs: dict) -> tuple:
        return tuple(through(arg) if outside(arg) else arg for arg in args), kwargs

    def after_first(args: tuple, kwargs: dict) -> tuple:
        return args[:1] + every(args[1:], kwargs)[0], kwargs

    def first_or_iterable(args: tuple, kwargs: dict) -> tuple:
        if 'iterable' in kwargs and outside(kwargs['iterable']):
            kwargs = {**kwargs, 'iterable': through(kwargs['iterable'])}
        return first(args, kwargs)

    def sequence(args: tuple, kwargs: dict) -> tuple:
        # reversed() of a value from outside: Python's own reverse iterator over it, each item checked as it comes
        if args and outside(args[0]):
            if args[0] is _BUILTINS_DICT:
                raise SandboxRefusal('The builtins are not available in the sandbox')
            args = (_Reversing(_remembering(reversed(args[0]), granted, foreign, admitted)),) + args[1:]
        return args, kwargs

    def mapping(args: tuple, kwargs: dict) -> tuple:
        if len(args) != 1:
            return args, kwargs
        source = args[0]
        if hasattr(source, 'keys'):
            if not outside(source):
                return args, kwargs
            if source is _BUILTINS_DICT:
                raise SandboxRefusal('The builtins are not available in the sandbox')
            # Python's own copy first, so a dict subclass gives what it holds, as in Python; then each key and value
            # is checked
            items = [
                (_outside_item(key, granted, foreign, admitted), _outside_item(value, granted, foreign, admitted))
                for key, value in dict(source).items()
            ]
            return (items,), kwargs
        # Pairs: a pair from outside (in the script's own list too) is unpacked through the guard
        pairs = (tuple(through(pair)) if outside(pair) else pair for pair in through(source))
        return (pairs,), kwargs

    classes = [
        (real, _stand_in(real, arguments))
        for real, arguments in (
            (list, first),
            (tuple, first),
            (set, first),
            (frozenset, first),
            (dict, mapping),
            (zip, every),
            (map, after_first),
            (filter, after_first),
            (enumerate, first_or_iterable),
            (reversed, sequence),
        )
    ]

    def marking_result(real: Callable) -> Callable:
        """Sum's own reduction (``total = total + item``, repeated) runs in C: the same leak _guarded_binop
        closes for a script's own ``+`` (#4304), but unreachable by the AST transform, since the loop is never
        in the script's own source. Mark what sum folds in before its own loop runs: each item the iterable
        yields, and the start value, exactly as _guarded_binop marks a foreign operand (an overriding type's
        own item leaves the accumulated total itself remembered, once sum has produced it). sorted, any, all,
        max, min and iter never need this: each returns one of the already-item-checked values the iteration
        guard produced, a bool, or a new container that only reorders them, never one that recombines their
        contents.
        """

        def call(*args: Any, **kwargs: Any) -> Any:
            if not args:
                return real(*args, **kwargs)
            start = args[1] if len(args) > 1 else kwargs.get('start')
            remember_result = False

            def mark_each(iterable: Any) -> Any:
                nonlocal remember_result
                for item in iterable:
                    if _not_the_scripts(item, foreign):
                        if type(item) is dict or type(item) in (list, tuple, set, frozenset):
                            _mark_result_items(item, granted, foreign, admitted)
                        else:
                            remember_result = True
                    yield item

            if start is not None and _not_the_scripts(start, foreign):
                if type(start) is dict or type(start) in (list, tuple, set, frozenset):
                    _mark_result_items(start, granted, foreign, admitted)
                else:
                    remember_result = True
            source = through(args[0]) if outside(args[0]) else args[0]
            args = (mark_each(source),) + args[1:]
            result = real(*args, **kwargs)
            if remember_result:
                _remember(result, foreign)
            return result

        return _named(call, real.__name__)

    made: Dict[str, Any] = {real.__name__: stand_in for real, stand_in in classes}
    made[sum.__name__] = marking_result(sum)
    for real, arguments in (
        (sorted, first),
        (any, first),
        (all, first),
        (max, first_if_alone),
        (min, first_if_alone),
        (iter, first_if_alone),
    ):
        made[real.__name__] = _calling(real, arguments)

    reals = {id(stand_in): (stand_in, real) for real, stand_in in classes}
    reals.update({id(stand_in): (stand_in, real) for real, stand_in in _ENUM_STAND_INS.values()})

    def sandbox_isinstance(obj: Any, classinfo: Any, /) -> bool:
        return isinstance(obj, _real_classes(classinfo, reals))

    def sandbox_issubclass(cls: Any, classinfo: Any, /) -> bool:
        return issubclass(cls, _real_classes(classinfo, reals))

    def sandbox_next(*args: Any) -> Any:
        if len(args) not in (1, 2) or not outside(args[0]):
            return next(*args)
        item = next(args[0], _UNRECORDED) if len(args) == 2 else next(args[0])
        if item is _UNRECORDED:
            return args[1]  # the script's own default
        return _outside_item(item, granted, foreign, admitted)

    def sandbox_setattr(ob: Any, name: str, value: Any, /) -> None:
        _guarded_setattr(ob, name, value, foreign=foreign)

    def sandbox_delattr(ob: Any, name: str, /) -> None:
        _guarded_delattr(ob, name, foreign=foreign)

    made['isinstance'] = _named(sandbox_isinstance, 'isinstance')
    made['issubclass'] = _named(sandbox_issubclass, 'issubclass')
    made['next'] = _named(sandbox_next, 'next')
    made['setattr'] = _named(sandbox_setattr, 'setattr')
    made['delattr'] = _named(sandbox_delattr, 'delattr')
    made['type'] = _run_type({id(real): (real, stand_in) for real, stand_in in classes})
    return made


def _counter_clone(counter: collections.Counter) -> collections.Counter:
    """A new Counter of *counter*'s own type with its counts and instance attributes, built without its constructor.

    ``dict.__new__`` makes the instance of the same class without running its ``__init__``, and ``dict.update`` copies
    the counts as stored (``Counter.update`` would add to them). The instance attributes are copied one level deep, as
    ``copy.copy`` would.
    """
    clone = dict.__new__(type(counter))
    dict.update(clone, counter)
    own = getattr(counter, '__dict__', None)
    if own:
        clone.__dict__.update(own)
    return clone


def _guarded_inplace(op: str, x: Any, y: Any, *, foreign: Dict[int, Any] | None = None) -> Any:
    """``x op= y`` through the write guard.

    A type without an in-place form gets a new value as Python gives it. An
    object the script did not create is refused. A list or dict (the values
    the write guard lets a script change) changes in place; anything else gets
    the new value of the plain operation, so it is never changed in place.
    """
    if not hasattr(type(x), _INPLACE_METHODS[op]):
        return _INPLACE_OPS[op](x, y)
    if _not_the_scripts(x, foreign):
        raise TypeError(f"In-place '{op}' on {_NOT_THE_SCRIPTS}")
    if type(x) in (dict, list) or hasattr(x, '_guarded_writes'):
        return _INPLACE_OPS[op](x, y)
    method = _INPLACE_METHODS[op]
    if isinstance(x, collections.Counter) and getattr(type(x), method) is getattr(collections.Counter, method, None):
        # A Counter's in-place operators take any mapping and keep its counting (|= keeps the larger count); its
        # plain operators take only a Counter. So the in-place form runs on a copy: the same value, still a new one.
        # The same for a script's subclass that inherits the operator. The copy is made here, never by the value's
        # own copy(): a subclass's constructor may take other arguments, and its copy() may hand back the value
        # itself, which the in-place form would then change
        return _INPLACE_OPS[op](_counter_clone(x), y)
    return _BINARY_OPS[op](x, y)


def _wrapped_call(name: str, args: list, template: ast.AST) -> ast.Call:
    """A call to the sandbox's own *name* with *args*, placed at *template*'s source location."""
    new_node = ast.Call(func=ast.Name(name, ast.Load()), args=args, keywords=[])
    ast.copy_location(new_node, template)
    ast.fix_missing_locations(new_node)
    return new_node


def _unpack_sequence(it: Any, spec: Dict[str, Any], _getiter_: Callable) -> list:
    """The items of *it*, through the guard, for Python to unpack into a tuple target.

    It takes no more than Python itself would (RestrictedPython's ``guarded_unpack_sequence`` lists the whole
    iterable first, so ``a, b = itertools.count()`` never reached the ``ValueError``): only a starred target
    takes everything. A target nested in this one gets the same guard when Python reaches it, not before, so an
    earlier name is already bound and a length that does not fit stops the statement where Python stops it.
    """
    items = _getiter_(it)
    ret = list(items if spec['starred'] else itertools.islice(items, spec['min_len'] + 1))
    _guard_nested_targets(ret, spec, _getiter_)
    return ret


def _guard_nested_targets(values: list, spec: Dict[str, Any], _getiter_: Callable) -> None:
    """Wrap each of *values* that Python will unpack again, so that unpacking goes through the guard too."""
    fits = len(values) >= spec['min_len'] if spec['starred'] else len(values) == spec['min_len']
    if not fits:
        return  # Python raises before it looks inside any of them
    for index, child_spec in spec['childs']:
        values[index] = _Unpacking(values[index], child_spec, _getiter_)
    if spec['rest'] is not None:
        # ``*(a, (b, c)) = x``: what the star captures is unpacked again, and RestrictedPython has no spec for it
        before, after, rest_spec = spec['rest']
        end = len(values) - after
        captured = values[before:end]
        _guard_nested_targets(captured, rest_spec, _getiter_)
        values[before:end] = captured


class _Unpacking:
    """A value in the place of a nested target: unpacked through the guard when Python unpacks it."""

    __slots__ = ('_value', '_spec', '_getiter')

    def __init__(self, value: Any, spec: Dict[str, Any], _getiter_: Callable) -> None:
        """Keep *value* and its target's *spec* until then."""
        self._value, self._spec, self._getiter = value, spec, _getiter_

    def __iter__(self) -> Any:
        """The guarded items."""
        return iter(_unpack_sequence(self._value, self._spec, self._getiter))


def _iter_unpack_sequence(it: Any, spec: Dict[str, Any], _getiter_: Callable) -> Any:
    """:func:`_unpack_sequence` for each item of a ``for`` loop or comprehension with a tuple target."""
    for item in _getiter_(it):
        yield _unpack_sequence(item, spec, _getiter_)


class _SandboxTransformer(RestrictingNodeTransformer):
    """RestrictingNodeTransformer, plus the AST shapes it leaves untouched that still reach a value from outside
    the script without going through any of its guards (#4304): a binary operator (CPython's BINARY_OP opcode
    calls the operand type's own ``__add__`` and friends directly, in C) and a ``*``/``**`` spread in a literal
    or a call (Python unpacks both before any guard runs; a plain ``a, b = x`` unpack is already covered, by
    RestrictedPython's own ``protect_unpack_sequence``, through ``_getiter_``). That protection looks for a tuple
    target only, and ``yield from`` delegates in C: both are covered here too (#4430).
    """

    def visit_List(self, node: ast.List) -> Any:
        node = super().visit_List(node)
        if not isinstance(node.ctx, ast.Store):
            return node
        # ``[a, b] = x`` means exactly ``a, b = x``: as a tuple target it gets protect_unpack_sequence. The children
        # are visited first, so the statement holding the target (assignment, for, with) sees the tuple.
        target = ast.Tuple(elts=node.elts, ctx=node.ctx)
        ast.copy_location(target, node)
        return target

    def gen_unpack_spec(self, tpl: ast.Tuple) -> ast.Dict:
        """RestrictedPython's spec, plus whether the target is starred, and the spec of a tuple under the star
        (see :func:`_unpack_sequence`).
        """
        spec = super().gen_unpack_spec(tpl)
        starred = False
        rest: ast.expr = ast.Constant(None)
        for index, element in enumerate(tpl.elts):
            if isinstance(element, ast.Starred):
                starred = True
                if isinstance(element.value, ast.Tuple):
                    after = len(tpl.elts) - index - 1
                    inner = self.gen_unpack_spec(element.value)
                    rest = ast.Tuple(elts=[ast.Constant(index), ast.Constant(after), inner], ctx=ast.Load())
        spec.keys += [ast.Constant('starred'), ast.Constant('rest')]
        spec.values += [ast.Constant(starred), rest]
        return spec

    def visit_Assign(self, node: ast.Assign) -> Any:
        """RestrictedPython copies the right side's expression into each target of ``a = b, c = x``, which runs it
        once per target and unpacks the last target first. Python runs it once and assigns left to right.
        """
        if len(node.targets) == 1 or not any(isinstance(target, (ast.Tuple, ast.List)) for target in node.targets):
            return super().visit_Assign(node)
        node = self.node_contents_visit(node)
        # A name the script cannot spell (leading underscore), deleted again so a class body does not keep it.
        name = self.gen_tmp_name()
        assigns: list = []
        for target in node.targets:
            value: ast.expr = ast.Name(name, ast.Load())
            if isinstance(target, ast.Tuple):
                value = self.protect_unpack_sequence(target, value)
            assigns.append(ast.Assign(targets=[target], value=value))
        store = ast.Assign(targets=[ast.Name(name, ast.Store())], value=node.value)
        cleanup = ast.Try(body=assigns, handlers=[], orelse=[], finalbody=[self.gen_del_stmt(name)])
        for new_node in (store, cleanup):
            copy_locations(new_node, node)
        return [store, cleanup]

    def visit_With(self, node: ast.With) -> Any:
        """RestrictedPython moves a tuple target's unpacking into the body, after *every* context expression. So
        that ``with a() as [x], b(x):`` still binds ``x`` first, such a statement is nested, which means the same.
        """
        for index, item in enumerate(node.items[:-1]):
            if isinstance(item.optional_vars, (ast.Tuple, ast.List)):
                inner = ast.With(items=node.items[index + 1 :], body=node.body)
                ast.copy_location(inner, node)
                node.items = node.items[: index + 1]
                node.body = [inner]
                break
        return super().visit_With(node)

    def visit_YieldFrom(self, node: ast.YieldFrom) -> Any:
        node = super().visit_YieldFrom(node)
        node.value = _wrapped_call('_delegate_', [node.value], node.value)
        return node

    def visit_BinOp(self, node: ast.BinOp) -> Any:
        node = super().visit_BinOp(node)
        key = _BINOP_TYPE_TO_KEY.get(type(node.op))
        if key is None:
            return node
        return _wrapped_call('_binop_', [ast.Constant(key), node.left, node.right], node)

    def visit_Starred(self, node: ast.Starred) -> Any:
        node = super().visit_Starred(node)
        if not isinstance(node.ctx, ast.Load):
            return node  # an assignment target (a, *b = x): protect_unpack_sequence already covers it
        node.value = _wrapped_call('_getiter_', [node.value], node.value)
        return node

    def visit_keyword(self, node: ast.keyword) -> Any:
        node = super().visit_keyword(node)
        if node.arg is None:  # f(**d)
            node.value = _wrapped_call('_getmapping_', [node.value], node.value)
        return node

    def visit_Dict(self, node: ast.Dict) -> Any:
        node = super().visit_Dict(node)
        for i, key in enumerate(node.keys):
            if key is None:  # {**d}
                node.values[i] = _wrapped_call('_getmapping_', [node.values[i]], node.values[i])
        return node


# warnings.catch_warnings() swaps the interpreter-GLOBAL filter list, so two
# concurrent compiles would race on it (one thread's restore can clobber the
# other's filter mid-compile). The compile step is fast — one lock serializes
# it without meaningfully gating sandbox throughput.
_COMPILE_LOCK = threading.Lock()

# A warning raised while a script runs (such as the FutureWarning re.compile gives for a pattern a later Python
# will read differently) goes, by default, to the process's real stderr, past the sandbox's own stdout/stderr —
# the run may hold the GIL for up to its timeout, far too long to serialize behind one lock the way the compile
# step above does. warnings.showwarning is installed over once, at import time, never swapped again: it is itself
# thread-safe (a dict keyed by the calling thread's id, read and written under one short-held lock), and each run
# registers its own list in it for the run's own duration, so a warning from the run's thread is collected into
# the run's own stderr instead of the process's. A thread with nothing registered (code outside the sandbox) is
# unaffected: it reaches the original showwarning as before. Not fixed by this: Python's own default warnings
# filter shows an identical (message, category, line) combination only once per process, so two different runs
# that trigger the exact same warning may see it on the first only — a pre-existing limit of the warnings module
# itself, not of the sandbox.
_REAL_SHOWWARNING = warnings.showwarning
_WARNING_SINKS: Dict[int, list] = {}
_WARNING_SINKS_LOCK = threading.Lock()
_WARNING_STREAM: Any = None  # line-buffered stream set only inside a worker subprocess
_MAX_WARNINGS_PER_RUN = 50  # bounds the host process's own diagnostic buffer for one run (CodeRabbit review of
# PR #4400, 2026-12-16): unlike stdout/stderr text, nothing truncates this list while the run is still going,
# so a script that provokes many distinct warnings (a different (message, category, line) each time, past the
# warnings module's own per-process dedup) would otherwise grow it without limit.


def _sandboxed_showwarning(
    message: Any, category: Any, filename: str, lineno: int, file: Any = None, line: Any = None
) -> None:
    with _WARNING_SINKS_LOCK:
        sink = _WARNING_SINKS.get(threading.get_ident())
    if sink is None:
        _REAL_SHOWWARNING(message, category, filename, lineno, file, line)
    elif len(sink) < _MAX_WARNINGS_PER_RUN:
        # No file/line: the module that raises it (re, for instance) may run one of the sandbox's own Python
        # wrappers (_re_wrapper) between the script and itself, so the real file/line the warning machinery
        # reports is the wrapper's, not the script's — misleading rather than useful; the category and message
        # on their own are not.
        line_text = f'{getattr(category, "__name__", category)}: {message}'
        sink.append(line_text)
        if _WARNING_STREAM is not None:
            try:
                _WARNING_STREAM.write(line_text + '\n')
                _WARNING_STREAM.flush()
            except OSError:
                pass


warnings.showwarning = _sandboxed_showwarning


# Importing ``ai.common.sandbox`` runs the ``ai`` packages' ``depends()`` calls, which take the engine's
# install.lock. The parent has already installed those files, so the worker is told which ones are done
# and never waits on another process's install with the script's wall clock running.
_WORKER_BOOTSTRAP = (
    'import json, sys; '
    'd = json.loads(sys.stdin.buffer.read()); '
    'sys.path[:] = d["path"]; '
    'sys.argv = ["sandbox"] + (["--shared-host"] if d.get("shared_host") else []); '
    'done = d.get("depends_done"); '
    'done and __import__("depends")._processed.update(done); '
    'from ai.common.sandbox import _worker_main; '
    '_worker_main(d)'
)


def _compile_script(code: str) -> tuple[Any, Dict[str, Any] | None]:
    """Compile *code* with RestrictedPython; returns ``(compiled, error_response)``."""
    try:
        # compile_restricted emits a SyntaxWarning ("Prints, but never reads
        # 'printed' variable") for ANY code that prints without reading the
        # collector variable. Stdout is collected via PrintCollector below,
        # so the hint is meaningless noise for every sandboxed script —
        # suppress exactly that message around the compile; any OTHER
        # SyntaxWarning a script provokes still surfaces. The lock makes
        # the global-filter swap safe under concurrent executions.
        with _COMPILE_LOCK, warnings.catch_warnings():
            warnings.filterwarnings(
                'ignore', category=SyntaxWarning, message=r".*Prints, but never reads 'printed' variable"
            )
            compiled = compile_restricted(
                code,
                filename='<agent_script>',
                mode='exec',
                policy=_SandboxTransformer,
            )
    except SyntaxError as exc:
        return None, {
            'stdout': '',
            'stderr': str(exc),
            'exit_code': 1,
            'timed_out': False,
        }

    # compile_restricted returns None when it encounters policy violations
    if compiled is None:
        return None, {
            'stdout': '',
            'stderr': 'Code blocked by RestrictedPython compilation policy.',
            'exit_code': 1,
            'timed_out': False,
        }
    return compiled, None


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    """Terminate a worker subprocess and its process group, even if it ignores SIGTERM."""
    if proc.returncode is not None:
        return
    try:
        if os.name == 'nt':
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


_MAX_WIRE_DEPTH = 100


def _encode_wire(value: Any, _depth: int = 0) -> Any:
    """Tag list/tuple/dict so JSON IPC preserves tuples and non-string dict keys without collision."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if _depth >= _MAX_WIRE_DEPTH:
        raise RecursionError('result nesting exceeds IPC limit')
    if isinstance(value, list):
        return ['l', [_encode_wire(item, _depth + 1) for item in value]]
    if isinstance(value, tuple):
        return ['t', [_encode_wire(item, _depth + 1) for item in value]]
    if isinstance(value, dict):
        return ['d', [[_encode_wire(k, _depth + 1), _encode_wire(val, _depth + 1)] for k, val in value.items()]]
    raise TypeError(type(value).__name__)


def _decode_wire(value: Any) -> Any:
    """Inverse of ``_encode_wire``."""
    if type(value) is not list:
        return value
    tag, items = value
    if tag == 'l':
        return [_decode_wire(item) for item in items]
    if tag == 't':
        return tuple(_decode_wire(item) for item in items)
    if tag == 'd':
        return {_decode_wire(k): _decode_wire(val) for k, val in items}
    raise ValueError(tag)


def _limit_cpu_time_windows(seconds: int) -> bool:
    """Put this process in a Job Object that the kernel terminates after *seconds* of user CPU time.

    Windows counterpart of ``RLIMIT_CPU``: it needs no GIL, so it fires while a script is
    inside one long C call. Returns False when the job cannot be set up.
    """
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_int64),
            ('PerJobUserTimeLimit', ctypes.c_int64),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    job_object_basic_limit_information = 2
    job_object_limit_process_time = 0x00000002

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    limits = _BasicLimits()
    limits.PerProcessUserTimeLimit = int(seconds) * 10_000_000  # 100 ns units
    limits.LimitFlags = job_object_limit_process_time
    if not kernel32.SetInformationJobObject(
        job, job_object_basic_limit_information, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        return False
    # The job lives as long as the process is in it, so its handle can stay open until exit.
    return bool(kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()))


def _die_with_parent_linux(parent_pid: int | None) -> None:
    """Have the kernel SIGKILL this worker the moment the engine that started it dies (Linux only).

    ``PR_SET_PDEATHSIG`` needs no GIL, so it ends a script stuck in one C call at once,
    whatever the core count. A parent that died before the call is caught by ``getppid``.
    """
    import ctypes

    pr_set_pdeathsig = 1
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(pr_set_pdeathsig, int(signal.SIGKILL), 0, 0, 0) != 0:
        return
    if parent_pid is not None and os.getppid() != parent_pid:
        os._exit(1)


_ENGINE_JOB: int | None = None
_ENGINE_JOB_LOCK = threading.Lock()


def _engine_job_windows() -> int | None:
    """The engine's one ``KILL_ON_JOB_CLOSE`` Job Object, made on first use and kept open for the process's life.

    When the engine dies its handle closes and the kernel ends every worker in the job.
    Returns None when the job cannot be made.
    """
    global _ENGINE_JOB
    with _ENGINE_JOB_LOCK:
        if _ENGINE_JOB is not None:
            return _ENGINE_JOB
        import ctypes
        from ctypes import wintypes

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ('PerProcessUserTimeLimit', ctypes.c_int64),
                ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', wintypes.DWORD),
                ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t),
                ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t),
                ('PriorityClass', wintypes.DWORD),
                ('SchedulingClass', wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_uint64)
                for name in (
                    'ReadOperationCount',
                    'WriteOperationCount',
                    'OtherOperationCount',
                    'ReadTransferCount',
                    'WriteTransferCount',
                    'OtherTransferCount',
                )
            ]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ('BasicLimitInformation', _BasicLimits),
                ('IoInfo', _IoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t),
                ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t),
                ('PeakJobMemoryUsed', ctypes.c_size_t),
            ]

        job_object_extended_limit_information = 9
        job_object_limit_kill_on_job_close = 0x00002000

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = job_object_limit_kill_on_job_close
        if not kernel32.SetInformationJobObject(
            job, job_object_extended_limit_information, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            kernel32.CloseHandle(job)
            return None
        # Never closed: the handle must live exactly as long as the engine does.
        _ENGINE_JOB = int(job)
        return _ENGINE_JOB


def _assign_to_engine_job_windows(proc: subprocess.Popen[bytes]) -> bool:
    """Put a just-started worker in the engine's kill-on-close job, before it is sent a script."""
    import ctypes
    from ctypes import wintypes

    job = _engine_job_windows()
    handle = getattr(proc, '_handle', None)
    if job is None or handle is None:
        return False
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    return bool(kernel32.AssignProcessToJobObject(job, int(handle)))


def _depends_done() -> list[str]:
    """Requirement files this process's ``depends()`` has installed, for the worker to skip."""
    module = sys.modules.get('depends')
    processed = getattr(module, '_processed', None)
    # list() copies the set in one C step, so another thread's depends() adding to it cannot break the walk
    return sorted(p for p in list(processed) if isinstance(p, str)) if isinstance(processed, set) else []


def _worker_main(payload: Dict[str, Any]) -> None:
    """Entry point invoked inside the isolated worker subprocess."""
    global _WARNING_STREAM
    if sys.platform.startswith('linux'):
        raw_ppid = payload.get('parent_pid')
        try:
            _die_with_parent_linux(raw_ppid if isinstance(raw_ppid, int) and not isinstance(raw_ppid, bool) else None)
        except (OSError, AttributeError):
            pass
    if 'int_max_str_digits' in payload:
        sys.set_int_max_str_digits(payload['int_max_str_digits'])
    # Self-deadline so an orphaned worker exits on its own if its parent dies. Linux and
    # Windows also end it the moment the engine dies (parent-death signal, kill-on-close
    # job); macOS has neither, so there the CPU cap below is the only bound on a C call.
    timeout = payload.get('timeout')
    deadline_timer: threading.Timer | None = None
    if isinstance(timeout, (int, float)) and timeout >= 0:
        deadline_timer = threading.Timer(timeout + 2, os._exit, (1,))
        deadline_timer.daemon = True
        deadline_timer.start()
        raw_cpus = payload.get('cpu_count')
        cpus = (
            raw_cpus
            if isinstance(raw_cpus, int) and not isinstance(raw_cpus, bool) and raw_cpus >= 1
            else (os.cpu_count() or 1)
        )
        # Total process CPU across all threads scales with available cores so a
        # multi-threaded native script is not killed before its wall timeout.
        cap = max(1, int(timeout) + 3) * cpus
        if os.name == 'nt':
            # Kernel CPU cap: works while the script holds the GIL in one C call.
            # Best effort; the timer above still covers a script that sleeps.
            try:
                _limit_cpu_time_windows(cap)
            except (OSError, AttributeError, ValueError):
                pass
        else:
            import resource

            # SIGXCPU from the kernel: works while the script holds the GIL in one C call.
            # Clamp against any tighter inherited hard limit so setrlimit never fails with ValueError.
            cur_soft, cur_hard = resource.getrlimit(resource.RLIMIT_CPU)
            new_hard = cap + 1 if cur_hard == resource.RLIM_INFINITY else min(cap + 1, cur_hard)
            new_soft = min(cap, new_hard)
            if cur_soft == resource.RLIM_INFINITY or new_soft < cur_soft:
                resource.setrlimit(resource.RLIMIT_CPU, (new_soft, new_hard))
    res_fd = os.dup(1)
    warn_fd = os.dup(2)
    devnull = os.open(os.devnull, os.O_RDWR)
    try:
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
    finally:
        os.close(devnull)
    res_stream = os.fdopen(res_fd, 'wb')
    warn_stream = os.fdopen(warn_fd, 'w', encoding='utf-8', errors='replace', buffering=1)
    _WARNING_STREAM = warn_stream
    try:
        raw_allowed = payload.get('allowed_modules')
        allowed = None if raw_allowed is None else set(raw_allowed)
        remaining_chars = _MAX_OUTPUT + 1

        def _forward_print(text: str) -> None:
            nonlocal remaining_chars
            if remaining_chars <= 0 or not text:
                return
            chunk = text[:remaining_chars]
            remaining_chars -= len(chunk)
            try:
                res_stream.write(chunk.encode('utf-8', errors='replace'))
                res_stream.flush()
            except OSError:
                remaining_chars = 0

        response = _execute_in_process(payload['code'], allowed_modules=allowed, on_print=_forward_print)
        wire = dict(response)
        if 'result' in response:
            try:
                wire['result'] = _encode_wire(response['result'])
                encoded = json.dumps(wire).encode('utf-8')
            except BaseException:  # noqa: BLE001 - result may exceed depth or raise in overridden container methods
                try:
                    wire['result'] = repr(response['result'])
                except BaseException:  # noqa: BLE001 - result may exceed int_max_str_digits or raise in __repr__
                    wire['result'] = f'<unrepresentable {type(response["result"]).__name__}>'
                encoded = json.dumps(wire).encode('utf-8')
        else:
            encoded = json.dumps(wire).encode('utf-8')
        sentinel = payload.get('sentinel')
        if sentinel:
            res_stream.write(f'\n{sentinel}\n'.encode('ascii'))
        res_stream.write(encoded)
        res_stream.flush()
    finally:
        if deadline_timer is not None:
            deadline_timer.cancel()
        _WARNING_STREAM = None
        warn_stream.flush()
        warn_stream.close()
        res_stream.close()
    os._exit(0)


def execute_sandboxed(
    code: str,
    *,
    allowed_modules: Set[str] | None = None,
    timeout: int | None = None,
) -> Dict[str, Any]:
    """Run *code* in a RestrictedPython sandbox and return the result.

    Returns a dict with ``stdout``, ``stderr``, ``exit_code``, ``timed_out``,
    and ``result`` (the value of a variable named ``result`` if set by the
    code).

    *allowed_modules*, if provided, is merged with ``_DEFAULT_ALLOWED_MODULES``
    to form the full allowlist.  Only modules in this set can be imported.
    """
    _, compile_error = _compile_script(code)
    if compile_error is not None:
        return compile_error

    sentinel = f'__RR_SANDBOX_{secrets.token_hex(16)}__'
    effective_timeout = timeout if timeout is not None else _TIMEOUT
    payload = json.dumps(
        {
            'code': code,
            'allowed_modules': None if allowed_modules is None else sorted(allowed_modules),
            'shared_host': is_shared_host(),
            'path': [p for p in sys.path if isinstance(p, str)],
            'int_max_str_digits': sys.get_int_max_str_digits(),
            'sentinel': sentinel,
            'timeout': effective_timeout,
            'cpu_count': os.cpu_count() or 1,
            'parent_pid': os.getpid(),
            'depends_done': _depends_done(),
        }
    ).encode('utf-8')

    marker = f'\n{sentinel}\n'.encode('ascii')
    try:
        proc = MeteredPopen(
            [sys.executable, '-I', '-c', _WORKER_BOOTSTRAP],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=(os.name != 'nt'),
        )
    except OSError as exc:
        return {
            'stdout': '',
            'stderr': _truncate(f'Sandbox worker failed to start: {exc}'),
            'exit_code': 1,
            'timed_out': False,
        }
    if os.name == 'nt':
        # Before the payload goes out, so no script runs outside the job. Best effort:
        # the worker's own CPU cap still bounds it if the job cannot be used.
        try:
            _assign_to_engine_job_windows(proc)
        except (OSError, AttributeError, ValueError):
            pass
    try:
        try:
            out_bytes, err_bytes = proc.communicate(input=payload, timeout=effective_timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_process_group(proc)
            try:
                out_bytes, err_bytes = proc.communicate(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass
                out_bytes = exc.stdout if isinstance(exc.stdout, bytes) else b''
                err_bytes = exc.stderr if isinstance(exc.stderr, bytes) else b''
            partial_out = out_bytes.partition(marker)[0]
            stdout = _truncate(partial_out.decode('utf-8', errors='replace')) if partial_out else ''
            warn_text = err_bytes.decode('utf-8', errors='replace').strip()
            stderr = f'[Execution timed out after {effective_timeout}s]'
            if warn_text:
                stderr += '\n' + warn_text
            return {
                'stdout': stdout,
                'stderr': _truncate(stderr),
                'exit_code': -1,
                'timed_out': True,
            }
        except OSError as exc:
            return {
                'stdout': '',
                'stderr': _truncate(f'Sandbox worker I/O error: {exc}'),
                'exit_code': 1,
                'timed_out': False,
            }
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        if proc.poll() is None:
            _kill_process_group(proc)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    if proc.returncode == 0 and out_bytes:
        _, found, body = out_bytes.rpartition(marker)
        if found:
            try:
                parsed = json.loads(body.decode('utf-8'))
                if isinstance(parsed, dict):
                    if 'result' in parsed:
                        parsed['result'] = _decode_wire(parsed['result'])
                    return parsed
            except (ValueError, TypeError, RecursionError):
                pass

    err_text = err_bytes.decode('utf-8', errors='replace').strip()
    if proc.returncode == 0 and not out_bytes and not err_text:
        return {'stdout': '', 'stderr': '', 'exit_code': 0, 'timed_out': False}
    return {
        'stdout': '',
        'stderr': _truncate(
            err_text
            or (
                'Sandbox worker returned malformed output.'
                if proc.returncode == 0 and out_bytes
                else f'Sandbox worker exited with code {proc.returncode}.'
            )
        ),
        'exit_code': proc.returncode if proc.returncode else 1,
        'timed_out': False,
    }


def _execute_in_process(
    code: str,
    *,
    allowed_modules: Set[str] | None = None,
    timeout: int | None = None,  # noqa: ARG001 - timeout is enforced by execute_sandboxed's subprocess
    on_print: Callable[[str], None] | None = None,
) -> Dict[str, Any]:
    """Run *code* in the current thread with RestrictedPython guards (no timeout kill)."""
    compiled, compile_error = _compile_script(code)
    if compile_error is not None:
        return compile_error

    # A task that shares the engine's host gets --shared-host (see the
    # hosting module). There, only the default modules are allowed: an extra
    # module (os, boto3, ...) or a package installed on demand runs with the
    # engine container's own access, not the user's.
    shared_host = is_shared_host()
    allowlist = _DEFAULT_ALLOWED_MODULES | (set() if shared_host else (allowed_modules or set()))
    # A call's extra modules: no name list, but still no module they hold that is not itself allowed
    granted = frozenset(allowlist - _DEFAULT_ALLOWED_MODULES)
    # This run's values from outside the script, by id (see _held_outside_script)
    foreign: Dict[int, Any] = {}
    # This run's modules the script may use as attribute receivers (imported, or read and checked)
    admitted: Dict[int, ModuleType] = {}

    # ── 1. Build safe builtins ─────────────────────────────────────────
    # RestrictedPython's safe_builtins is very minimal — it omits common
    # data-processing builtins that agents need (dict, list, enumerate, etc.).
    # We add back the ones that are safe for sandboxed computation.
    sandbox_builtins: Dict[str, Any] = dict(safe_builtins)
    import builtins as _builtins

    for _name in _EXTRA_SAFE_BUILTINS:
        sandbox_builtins[_name] = getattr(_builtins, _name)
    sandbox_builtins.update(_run_builtins(granted, foreign, admitted))

    # ── 2. Inject allowlist-only __import__ ────────────────────────────
    original_import = __builtins__.__import__ if hasattr(__builtins__, '__import__') else __import__

    def restricted_import(
        name: str, globals_: Any = None, locals_: Any = None, fromlist: Any = (), level: int = 0
    ) -> Any:
        top_level = name.split('.')[0]
        if level or top_level == 'builtins' or not _import_allowed(name, granted):
            where = ' on RocketRide Cloud' if shared_host else ''
            raise ImportError(
                f"Import of '{name}' is not allowed{where}. Allowed modules: {', '.join(sorted(allowlist))}"
            )
        # ``from <default module> import <name>``: the name must be on the module's list (or a listed submodule)
        listed = _MODULE_NAMES.get(name)
        for item in fromlist or ():
            if listed is not None and item not in listed and f'{name}.{item}' not in _MODULE_NAMES:
                raise ImportError(_not_available(f'{name}.{item}'))
        try:
            module = original_import(name, globals_, locals_, fromlist, level)
        except ModuleNotFoundError:
            # Module is allowed but not installed — auto-install via pip
            if top_level not in _DEFAULT_ALLOWED_MODULES:
                _pip_install(top_level)
                module = original_import(name, globals_, locals_, fromlist, level)
            else:
                raise
        # The module and each dotted prefix the import bound (import a.b as c binds a.b) are admitted receivers
        parts = name.split('.')
        for end in range(1, len(parts) + 1):
            imported = sys.modules.get('.'.join(parts[:end]))
            if isinstance(imported, ModuleType):
                admitted[id(imported)] = imported
        admitted[id(module)] = module
        if not fromlist:
            return module
        # ``from X import a, b`` binds what this returns: a module object holding only the checked names. This block
        # reads each name once, so the value bound is the value checked (for a package, Python's own import may have
        # read it before, and that read is not used). A name it lacks raises ImportError where Python binds it
        names = ModuleType(module.__name__)
        names.__file__ = getattr(module, '__file__', None)
        for item in fromlist:
            value = getattr(module, item, _UNRECORDED)
            if value is _UNRECORDED:
                # A submodule the import put only in sys.modules, where Python's own from-import looks for it too
                value = sys.modules.get(f'{module.__name__}.{item}', _UNRECORDED)
            if value is not _UNRECORDED:
                value = _checked(value, granted, ImportError, module, item, admitted)
                _remember(value, foreign)
                setattr(names, item, value)
        return names

    sandbox_builtins['__import__'] = restricted_import

    # ── 3. Execution namespace with RestrictedPython guards ──────────
    # RestrictedPython transforms print() calls to use PrintCollector.
    # After execution, the collected output is in the ``printed`` variable.
    print_factory: Any = PrintCollector
    if on_print is not None:

        class _ForwardingPrintCollector(PrintCollector):
            def write(self, text: str) -> None:
                super().write(text)
                if sandbox_globals.get('_print') is self:
                    on_print(text)

        print_factory = _ForwardingPrintCollector

    sandbox_globals: Dict[str, Any] = {
        '__builtins__': sandbox_builtins,
        '_getattr_': functools.partial(_guarded_getattr, granted=granted, foreign=foreign, admitted=admitted),
        '_getitem_': functools.partial(_guarded_getitem, granted=granted, foreign=foreign, admitted=admitted),
        '_getiter_': functools.partial(_guarded_getiter, granted=granted, foreign=foreign, admitted=admitted),
        '_delegate_': functools.partial(_guarded_delegate, granted=granted, foreign=foreign, admitted=admitted),
        # A for loop with a tuple target: each item goes through _getiter_ before it is unpacked
        '_iter_unpack_sequence_': _iter_unpack_sequence,
        '_write_': functools.partial(_guarded_write, foreign=foreign),
        '_inplacevar_': functools.partial(_guarded_inplace, foreign=foreign),
        '_binop_': functools.partial(_guarded_binop, granted=granted, foreign=foreign, admitted=admitted),
        '_getmapping_': functools.partial(_guarded_mapping_spread, granted=granted, foreign=foreign, admitted=admitted),
        '_print_': print_factory,
        '_apply_': _apply,
        '_unpack_sequence_': _unpack_sequence,
        '__metaclass__': type,
        '__name__': '<agent_script>',
    }

    # ── 5. Run on the current thread (subprocess enforces timeout) ─────
    stderr = ''
    exit_code = 0
    warning_sink: list = []
    ident = threading.get_ident()
    with _WARNING_SINKS_LOCK:
        _WARNING_SINKS[ident] = warning_sink
    try:
        exec(compiled, sandbox_globals)  # noqa: S102
    except SystemExit as e:
        if e.code is None:
            exit_code = 0
        elif isinstance(e.code, int):
            exit_code = e.code
        else:
            try:
                stderr = f'SystemExit: {e.code}'
            except BaseException:  # noqa: BLE001 - showing e.code itself may raise (e.g. a huge int inside it)
                stderr = f'SystemExit: a {type(e.code).__name__} that could not be shown as text'
            exit_code = 1
    except BaseException:
        # BaseException, not Exception: a script that raises KeyboardInterrupt, GeneratorExit or a bare
        # BaseException is not Exception, so it used to escape here and print its traceback to the
        # process's real stderr instead (the thread's default excepthook), past the sandbox entirely.
        stderr = traceback.format_exc()
        exit_code = 1
    finally:
        with _WARNING_SINKS_LOCK:
            _WARNING_SINKS.pop(ident, None)
        if warning_sink:
            stderr = (stderr + '\n' if stderr else '') + '\n'.join(warning_sink)

    # ── 6. Collect output ──────────────────────────────────────────────
    # RestrictedPython stores the PrintCollector instance as '_print';
    # calling it returns the collected text.
    _print_collector = sandbox_globals.get('_print')
    stdout = _truncate(_print_collector() if callable(_print_collector) else '')
    stderr = _truncate(stderr)

    result_val = sandbox_globals.get('result')
    response: Dict[str, Any] = {
        'stdout': stdout,
        'stderr': stderr,
        'exit_code': exit_code,
        'timed_out': False,
    }

    if result_val is not None:
        try:
            response['result'] = (
                result_val
                if isinstance(result_val, (str, int, float, bool, list, dict, type(None)))
                else repr(result_val)
            )
        except Exception:
            response['result'] = repr(result_val)

    return response


def _pip_install(package: str) -> None:
    """Auto-install a package via pip. Only called for non-default allowlisted modules."""
    subprocess.check_call(
        [sys.executable, '-m', 'pip', 'install', '--quiet', package],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    # Clear the import cache so the freshly installed module is found
    importlib.invalidate_caches()


def _truncate(text: str, max_size: int = _MAX_OUTPUT) -> str:
    """Truncate output to *max_size* characters, keeping head and tail."""
    if len(text) <= max_size:
        return text
    marker = f'\n\n... [truncated — {len(text)} chars total, limit {max_size}] ...\n\n'
    half = (max_size - len(marker)) // 2
    return text[:half] + marker + text[-half:]
