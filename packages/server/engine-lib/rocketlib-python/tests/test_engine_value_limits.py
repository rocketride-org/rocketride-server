# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Engine bindings fail one call, not the process, on unusual values from node code.

The python to json converters behind ``engLib.IJson`` (``setJsonValue``) and
``engLib.monitorDependencyDownload`` (``pyjson::dictToJson``) recursed with no limit, so a
dict or list that contains itself, or one nested very deep, ran the native stack
out. ``Entry.fromDict`` read fields with getters that throw on the wrong type
inside a noexcept function, which aborted the process. These run the real
engine bindings, so without the fixes the test process dies.
"""

import sys
import threading

import engLib
import pytest
from rocketlib.types import getObject

# The deepest nesting each converter accepts (pyjson.hpp): setJsonValue is
# bound by the thread stack, dictToJson by the json reader's own limit
IJSON_LIMIT = 256
DICT_LIMIT = 1000

# Secondary threads on macOS get 512 KiB of stack by default, and the engine's
# own worker threads are plain std::threads. Elsewhere engine threads get more
# (8 MiB on Linux), and sanitizer builds have larger frames, so keep the default
SMALL_STACK = 512 * 1024 if sys.platform == 'darwin' else 0


def _nested_dict(depth):
    """Return ``depth`` dicts nested in each other, built without recursion."""
    outer = inner = {}
    for _ in range(depth - 1):
        inner['n'] = {}
        inner = inner['n']
    return outer


def _nested_list(depth):
    """Return ``depth`` lists nested in each other, built without recursion."""
    outer = inner = []
    for _ in range(depth - 1):
        inner.append([])
        inner = inner[0]
    return outer


def _self_dict():
    d = {'a': 1}
    d['self'] = d
    return d


def _self_list():
    a = [1]
    a.append(a)
    return a


# Both take a dict at the top, which is one level of nesting
def _to_ijson(value):
    engLib.IJson({'m': value})


def _to_dependency_download(value):
    engLib.monitorDependencyDownload({'m': value})


CONVERTERS = [
    pytest.param(_to_ijson, IJSON_LIMIT, id='IJson'),
    pytest.param(_to_dependency_download, DICT_LIMIT, id='monitorDependencyDownload'),
]


def _on_small_stack(fn, *args):
    """Run ``fn`` on a thread with a 512 KiB stack on macOS and return what it raised."""
    raised = []

    def run():
        try:
            fn(*args)
        except BaseException as e:  # noqa: BLE001 - handed back to the test
            raised.append(e)

    old = threading.stack_size(SMALL_STACK)
    try:
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(old)
    return raised[0] if raised else None


# The wrapping dict is one level, so make(limit - 1) is exactly at the limit
@pytest.mark.parametrize('convert,limit', CONVERTERS)
@pytest.mark.parametrize('make', [_self_dict, _self_list], ids=['dict', 'list'])
def test_value_that_contains_itself_raises(convert, limit, make):
    assert isinstance(_on_small_stack(convert, make()), RecursionError)


@pytest.mark.parametrize('convert,limit', CONVERTERS)
@pytest.mark.parametrize('make', [_nested_dict, _nested_list], ids=['dict', 'list'])
def test_deep_value_raises_on_a_small_stack(convert, limit, make):
    assert isinstance(_on_small_stack(convert, make(100_000)), RecursionError)
    error = _on_small_stack(convert, make(limit))
    assert isinstance(error, RecursionError)
    assert f'more than {limit} levels' in str(error)


@pytest.mark.parametrize('convert,limit', CONVERTERS)
@pytest.mark.parametrize('make', [_nested_dict, _nested_list], ids=['dict', 'list'])
def test_nested_value_converts_on_a_small_stack(convert, limit, make):
    assert _on_small_stack(convert, make(50)) is None
    assert _on_small_stack(convert, make(limit - 1)) is None


def test_nested_value_keeps_its_content():
    j = engLib.IJson({'a': [1, {'b': 'c'}], 'd': _nested_dict(50)})
    assert j['a'][1]['b'] == 'c'


@pytest.mark.parametrize(
    'fields',
    [{'name': {}}, {'size': -1}, {'flags': 'x'}],
    ids=['name_object', 'size_negative', 'flags_text'],
)
def test_entry_field_of_wrong_type_raises(fields):
    # A bare Entry() has no url and returns before reading any field
    entry = getObject(obj={'name': 'seed.txt'})
    with pytest.raises(Exception, match='Json'):
        entry.fromDict(fields)


def test_entry_fields_of_right_type_are_read():
    entry = getObject(obj={'name': 'seed.txt'})
    entry.fromDict({'name': 'ok.txt', 'size': 10})
    assert entry.name == 'ok.txt'
    assert entry.size == 10
