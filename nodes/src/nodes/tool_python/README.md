# tool_python

A RocketRide tool node that lets an agent run small Python calculations or transformations when a built-in tool is not enough. Pick it for bounded code execution, not for integrations that need filesystem, network, or subprocess access.

## About RestrictedPython

RestrictedPython is a Python library for defining and enforcing a restricted execution environment. This node uses it to compile agent-supplied source with restricted guards and safe builtins.

## What it does

The node exposes one sandboxed execution tool and has no data lanes. It is suited to calculations, data reshaping, text processing, and other code that can run with the allowlisted imports; choose a purpose-built integration when the task needs an external system. The registered tool validates its input before passing it to the sandbox and returns the sandbox result rather than raising for an ordinary script error.

## As a tool

The node registers one function, `execute`. Pipeline agents call it as `<node id>.execute`, where the node id is this node's id in the pipeline (for example `tool_python_1.execute` for a node with id `tool_python_1`).

| Function | Description |
|---|---|
| `execute` | Run Python source in the restricted sandbox. |

`code` is required and must be a non-empty string. Use `print()` for visible output and assign a JSON-compatible value to `result` to return it structurally. The response has `stdout`, `stderr`, `exit_code` (0 success, 1 exception, -1 timeout), `timed_out`, and `result`; blocked imports or invalid code are reported through that result.

## Configuration

Start with the default timeout and no additional modules. The server name does not change the function's name: two Python nodes attached to one agent are told apart by node id.

### Execution timeout (seconds)

The value is clamped to 1–1200 seconds; absent or invalid input uses the sandbox default. Raise it only for a computation that genuinely needs longer, because an agent call remains occupied until the sandbox returns or times out.

### Additional Allowed Modules

Each configured module name is added to the sandbox's import allowlist. Keep this list empty for the narrowest environment; add a module only when the agent needs it and you accept the capabilities that module exposes. The tool description tells the agent the effective allowed-import list, and every other import raises `ImportError`.

## Notes

### Sandbox boundary

The node uses RestrictedPython's restricted compiler and safe builtins. A tool call requires a JSON object; a missing, blank, or non-string `code` value raises a validation error before execution.

### Names the sandbox does not offer

Each default module offers only the names a script needs, and no module object the script could not import itself. Reading a name a default module does not offer raises an error; when the sandbox has an alternative, the error also says what to use instead. Such a read used to return `None`. Only `collections.abc` and `json.decoder` import among the default modules' submodules. The sandbox's `type()` takes one argument: `type(x)` returns the type as before (for a class, the sandbox's own `type`, so `type(int) is type` holds), and `isinstance(x, type)` still asks whether `x` is a class. For a value whose type in Python is list, tuple, dict, set, frozenset, zip, map, filter, enumerate or reversed it returns the sandbox's own class of that name, so `type(x) is list` holds where it holds in Python (`reversed([1])` is not a `reversed` in Python either). That class is a subclass of Python's own, and the sandbox's `isinstance` and `issubclass` take it as Python's class, also in a tuple or a union (`list | None`). A type a library call hands out for one of these names (`typing.get_origin(typing.List[int])`) is Python's own class, not the sandbox's: test it with `issubclass(origin, list)`, which is true for a subclass too, not with `==` or `is` (`typing.get_origin` returns `None` for a plain class, so check that first). Other classes (`datetime.date`, `collections.abc.Sequence`) compare as before. `reversed(x)` and `iter(x)` of a value from outside give the sandbox's own iterator over it. These public names and forms are withheld, and a script that used them now fails:

| Name | Use instead |
|---|---|
| `operator.attrgetter`, `operator.methodcaller` | a lambda, such as `lambda x: x.name` |
| `operator.setitem`, `operator.delitem` | `obj[key] = value`, `del obj[key]` |
| `operator.iadd`, `iconcat`, `isub`, `imul`, `imatmul`, `itruediv`, `ifloordiv`, `imod`, `ipow`, `ilshift`, `irshift`, `iand`, `ior`, `ixor` | the operator itself: `x += y`, `x -= y`, ... |
| `typing.overload` | leave out the overload stubs and define the one function (it records functions in a registry shared by the whole process) |
| `re.purge` | compile a pattern once with `re.compile` and reuse it (it clears the pattern cache shared by the whole process) |
| `functools.wraps`, `functools.update_wrapper` | define the wrapper function plainly |
| `functools.singledispatch`, `functools.singledispatchmethod` | `isinstance` checks; a dict keyed by `type(x)` matches only the exact type, not subclasses |
| `dataclasses.dataclass`, `dataclasses.make_dataclass` | `collections.namedtuple`, `typing.NamedTuple` or a dict |
| `string.Formatter` | an f-string or the `format()` builtin (`str.format`/`format_map` are refused however their receiver is reached: directly, by RestrictedPython itself, or through a proxy that is not itself a `str` — `super()`, `typing.Annotated[str, ...]`, a `types.GenericAlias` over `str`, or a class wrapped by `functools.cache`/`lru_cache`) |
| `collections.UserString.format`, `collections.UserString.format_map` | an f-string or the `format()` builtin (`UserString` defines its own `format`/`format_map`, calling `self.data`'s; refused by name wherever it is read, since it is not `str`'s own method and the proxy check above does not apply to it) |
| `typing.get_type_hints`, `typing.ForwardRef` | `typing.get_origin` / `typing.get_args` on the type itself; an origin such as `list` is Python's own class, so test it with `issubclass(origin, list)` (true for a subclass too; a plain class has no origin), not `==` or `is` |
| `typing.Type` | `type` in the annotation (`cls: type`), or no annotation (`typing.Type` stands for Python's `type`, the class that creates classes) |
| `csv.register_dialect`, `csv.unregister_dialect` | dialect options passed to `csv.reader` or `csv.writer` |
| `calendar.setfirstweekday` | `firstweekday` passed to `calendar.Calendar` or `calendar.TextCalendar` |
| `calendar.LocaleTextCalendar`, `calendar.LocaleHTMLCalendar` | `calendar.TextCalendar`, `calendar.HTMLCalendar` |
| `enum.EnumType`, `enum.EnumMeta` | a class statement deriving from `enum.Enum`, or `enum.Enum('Name', 'A B')` |
| `type(name, bases, dict)` (the three-argument form) | a class statement, `collections.namedtuple` or `typing.NamedTuple` |
| `hashlib.algorithms_available`, `hashlib.algorithms_guaranteed` | `hashlib.new(name)`, which raises `ValueError` for an unknown name |
| `decimal.DefaultContext`, `decimal.BasicContext`, `decimal.ExtendedContext` | `decimal.localcontext(prec=...)`, `decimal.Context(prec=...)` or `decimal.getcontext()` |
| `random.seed`, `random.getstate`, `random.setstate` | `random.Random(seed)`, a generator of your own |
| `textwrap.TextWrapper.unicode_whitespace_trans` | `str.translate` with a table of your own |
| `functools.total_ordering` | `key=...` or `key=functools.cmp_to_key(compare)` passed to `sorted`, `min` or `max` (the decorator adds methods to whatever class it is given, a library's too) |
| `typing.runtime_checkable` | `hasattr(x, 'name')` for each method you need |
| `typing.final`, `typing.override`, `typing.dataclass_transform` | leave the marker out: it has no effect when the code runs (each sets an attribute on whatever it is given) |
| `pprint.pprint`, `pprint.pp`, `pprint.PrettyPrinter.pprint` | `print(pprint.pformat(x))` (with `sort_dicts=False` for `pp`), `print(printer.pformat(x))`: these write to the process's real output, past the sandbox's `print()` |
| `calendar.prmonth`, `calendar.prcal`, `calendar.TextCalendar.prmonth`, `prweek`, `pryear` | `print(calendar.month(year, month), end='')`, `print(calendar.calendar(year), end='')`, and the calendar's `formatmonth`, `formatweek`, `formatyear` the same way |
| `typing.reveal_type` | `print(type(x))` (it writes to the process's real standard error); `reveal_type(x)` also returns `x`, while `print` returns `None` |
| `abc.ABCMeta.register`, on any ABC (`numbers.Integral.register`, `collections.abc.Sized.register`, a class of the script's own) | the extra class in the script's own checks, such as `isinstance(x, (numbers.Integral, MyClass))`; `register` changes a registry shared by the whole process, so library checks would see it too |
| `X.mro()` | `isinstance` or `issubclass` (it hands out the class's bases) |
| an enum member name starting with `_` in the functional API (`enum.Enum('E', names)`, also on an enum of the script's own without members) | a name that starts with a letter, as in a class statement |
| `copy.dispatch_table`, `csv.field_size_limit`, `enum.global_enum`, `enum.global_enum_repr`, `enum.global_flag_repr`, `enum.global_str`, `typing.clear_overloads`, `calendar.HTMLCalendar.cssclasses`, `calendar.HTMLCalendar.cssclasses_weekday_head` | not available: each changes or holds state shared by the whole process |

The shared objects in this table are refused when read by attribute (also through an instance of their class), item, iteration over a value from a module, or import; assignment, `del` and in-place operators on them are refused however the script got them. The methods in it (`pprint.PrettyPrinter.pprint`, the `calendar.TextCalendar` printers, `abc.ABCMeta.register`) are refused however they are read: on a subclass, through an instance, on any ABC.

Any class that creates classes (a metaclass, such as `abc.ABCMeta` from an extra module) is refused when read by attribute, item, iteration (also the iteration a builtin such as `list(x)` or `max(x)` does) or import, not only the enum ones in the table. A route the next paragraph lists as not covered (a method's result, a module function's result) does not check what it hands out. A module the script got some other way (from a call, such as `sys.modules.get(...)` when `sys` is an extra module) cannot be used: reading any attribute of it is refused unless the script may import that module itself. A name a module does not have raises `AttributeError`, also a listed name the running Python lacks. A refused item or iteration value raises the sandbox's own refusal, not `KeyError` or `IndexError`, so `except KeyError` does not hide it.

On a value the script did not create (one read from a module or a library class, or from such a value, by attribute, item, iteration or import), item and attribute assignment, `del`, the `setattr`/`delattr` builtins and the in-place operators (`+=`, `|=`, ...) are refused. For a data structure (a list, dict or set, nested ones included) the message says to copy it first with `copy.deepcopy(x)` and change the copy, which leaves the module's value as it was. A module, or a class the script did not define, stays refused: copying keeps a class as it is, so the message says to make a value of the script's own instead, such as a dict. A copy the builtins make (`list(x)`, `tuple(x)`, `dict(x)`, `sorted(x)`, ...) or a slice of a list or tuple (`x[:]`) is the script's own, but the items in it stay refused, as when the script reads them from `x` itself, and so does an item a builtin hands back (`max(x)`, `next(iter(x))`); `copy.deepcopy(x)` gives items of the script's own. A slice of any other value from outside stays refused. A plain operator (`a + b`, `d | d2`, ...) and `*x` or `**d` in a literal or a call (`[*x]`, `{**d}`, `f(*x)`, `f(**d)`) are checked the same way: both run past the attribute and item guards in C, so an item or value they pulled out of something the script did not create stays refused; `sum(x, [])` is covered too, since its own `+` does the same pull. For a type that overrides the operator itself (`collections.UserList`, `OrderedDict`, a `deque`, ...), whose own result is not known here, the whole result stays refused instead, as any other value from outside would. Checking every plain operator this way costs real time, since each now runs as a function call instead of Python's own opcode (roughly an order of magnitude per operation; a tight loop that rebuilds a string with `s = s + c` loses CPython's own in-place growth and can turn quadratic — `+=` already paid a similar cost before this change, through the existing in-place-operator guard). The run's own timeout stops the script: when it runs out, the worker process running the script (and anything it started) is killed, and the call returns with `timed_out` set. Not covered: methods that change a value (`append`, `update`, `add`, ...), including one reached through the class itself rather than through the instance (`type(x).append(x, 1)`); the right side alone of an in-place operator (`x = []; x += h.LISTS`: only `x` itself is checked, not what `h.LISTS` hands into it); a list (not tuple) target of an unpacking assignment, a `for`, or a `with` (`[a] = h.LISTS`, `for [k, v] in h.NESTED_PAIRS`, `with ... as [a]`), and `yield from` over a value from outside; and values the script gets back from a call other than the builtins above, which are not tracked: a method's result (`d.values()`, `d.get(k)`, `x.copy()`), a module function's (`copy.copy`, `operator.getitem`, `random.choice`, `itertools.chain`, `collections.deque(x)`), a type a library call hands out (see `type()` above), and a class derived from a typing alias (`typing.List[int]`, `typing.Dict[str, int]`), whose base is Python's own class. A value a library class's descriptor builds from the script's own data (an Enum member's `value`, a partial's `args`, an exception's `args`) is the script's own.

The script's own values change as before, with these differences: an in-place operator on anything but a list or dict (a set, a `Counter`, a `bytearray`, a `deque`, an `OrderedDict`) gives a new value, so another name bound to the same object keeps the old one; and where the plain operator needs the same type, the in-place form now raises `TypeError` (`deque += [1]`, `OrderedDict |= [(k, v)]`; use `deque.extend(...)` and `od.update(...)` instead). A recursion that passes through one of the builtins above (`sum`, `max`, `map`, `list`, ...) reaches Python's recursion limit sooner, as each such call adds a frame: about 330 levels through `sum` instead of about 500.

`sorted`, `tuple`, `zip` and `bytes` are builtins again (RestrictedPython 9.0 dropped them), and a call written with `*` or `**` (`f(*args, **kwargs)`) works; both used to raise `NameError`. A warning a library gives (such as the `FutureWarning` `re` gives for a pattern a later Python will read differently) is collected into the run's own standard error, not the process's: each run registers its own sink for the duration of its thread. Not covered: two different runs that trigger the exact same warning (same message, category and line) may see it only on the first, since Python's own default warnings filter shows an identical one once per process — a limit of the warnings module itself, not of the sandbox. A pattern compiled with `re`'s DEBUG flag (reached as the name `re.DEBUG`, as the bare int 128, or through a non-module forwarder such as `typing.Annotated[re, ...]`) is refused in every `re` function that takes `flags`, since it would otherwise print the pattern's parse tree to the process's standard output, past the sandbox's `print()`; the same bit set in a `string.Template` subclass's own `flags` is refused the same way, before the subclass's own pattern compiles.

## Upstream docs

- [RestrictedPython documentation](https://restrictedpython.readthedocs.io/)

<!-- ROCKETRIDE:GENERATED:PARAMS START -->
<!-- Generated by nodes:docs-generate. Do not edit by hand. -->

## Schema

| Field | Type | Description | Default |
|---|---|---|---|
| `tool_python.allowedModules` | `array` | **Additional Allowed Modules**<br/>Modules the agent is allowed to import, in addition to the built-in defaults (math, json, re, collections, datetime, etc.). |  |
| `tool_python.moduleName` | `string` | **Module name** | `""` |
| `tool_python.serverName` | `string` | **Server name**<br/>Not used: agents call the tool as <node id>.execute. | `"python"` |
| `tool_python.timeout` | `integer` | **Execution timeout (seconds)**<br/>Maximum seconds a script may run before it is killed. Useful for long-running operations like network scans. Default is 20s, max is 1200s. | `20` |

## Source

[<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true" style="vertical-align:-0.15em;margin-right:0.35em"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg> View source](https://github.com/rocketride-org/rocketride-server/tree/develop/nodes/src/nodes/tool_python)
<!-- ROCKETRIDE:GENERATED:PARAMS END -->
