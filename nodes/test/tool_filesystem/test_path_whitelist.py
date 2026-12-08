# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A path whitelist with a regex that does not compile fails closed (#3870).

Dropping the bad row used to leave no pattern, and no pattern allows every
path. Now the call's policy refuses to build, so every tool call fails before
it touches the files, and save-time validation reports the pattern.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from test_read_size_cap import IInstance

_BROKEN = {'allowRead': True, 'allowWrite': True, 'pathWhitelist': [{'whitelistPattern': '^docs/('}]}


def _instance(settings):
    """The real IInstance with the call's ``settings`` and a ``self.files`` double."""
    inst = type('IInstanceUnderTest', (IInstance,), {'files': None})()
    inst.files = MagicMock()
    inst.settings = settings
    return inst


def test_a_write_outside_a_broken_whitelist_is_refused():
    inst = _instance(_BROKEN)

    with pytest.raises(ValueError, match='invalid path whitelist regex'):
        inst.write_file({'path': 'secret/x.txt', 'content': 'x'})
    inst.files.write.assert_not_called()


def test_a_broken_whitelist_keeps_the_tools_listed_and_fails_the_call(monkeypatch):
    def every(self):
        # The engine base lists every @tool_function; the stub base has no such method
        return {n: getattr(self, n) for n in dir(type(self)) if hasattr(getattr(type(self), n), '__tool_meta__')}

    monkeypatch.setattr(IInstance.__mro__[1], '_collect_tool_methods', every, raising=False)
    inst = _instance(_BROKEN)

    assert {'read_file', 'write_file', 'list_directory'} <= set(inst._collect_tool_methods())
    with pytest.raises(ValueError, match='invalid path whitelist regex'):
        inst._collect_tool_methods()['read_file']({'path': 'secret/x.txt'})
    inst.files.read.assert_not_called()


def test_an_invalid_row_beside_a_valid_one_still_fails_the_call():
    rows = [{'whitelistPattern': '^docs/'}, {'whitelistPattern': '^docs/('}]
    inst = _instance({**_BROKEN, 'pathWhitelist': rows})

    with pytest.raises(ValueError, match='invalid path whitelist regex'):
        inst.write_file({'path': 'docs/x.txt', 'content': 'x'})
    inst.files.write.assert_not_called()


def test_a_valid_whitelist_still_refuses_a_path_outside_it():
    inst = _instance({**_BROKEN, 'pathWhitelist': [{'whitelistPattern': '^docs/'}]})

    with pytest.raises(ValueError, match='does not match any allowed path pattern'):
        inst.write_file({'path': 'secret/x.txt', 'content': 'x'})
    inst.write_file({'path': 'docs/x.txt', 'content': 'x'})
    inst.files.write.assert_called_once()


def test_validation_reports_the_broken_pattern(monkeypatch):
    from tool_filesystem import IValidator as validator

    given: list[str] = []
    monkeypatch.setattr(validator, 'warning', given.append)
    # The resolver is the engine's: the test hands the validator the resolved view directly
    checker = type('V', (validator.IValidator,), {'config': None, '_resolved': lambda self: _BROKEN})()

    checker.validateConfig(syntaxOnly=False)

    assert len(given) == 1 and "'^docs/('" in given[0]
