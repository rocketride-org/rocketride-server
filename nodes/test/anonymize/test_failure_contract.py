# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Tests for the anonymize node's failure contract in ``IInstance``.

If ``writeClassifications`` fails, ``flush()`` must not emit the text the node
was holding, which is still the unredacted input. ``IInstance.py`` is loaded by
file path under a synthetic package, with ``rocketlib`` and the package's
``IGlobal`` stubbed through ``monkeypatch`` so they are restored afterwards. The
package's ``anonymize`` helper module is the real one, loaded the same way.

The redaction (style and mask character) is the call's own setting, read from
``self.settings`` when the classifications arrive, so a setting that does not
resolve is one more way ``writeClassifications`` can fail.

Usage:
    ./builder.cmd nodes:test --pytest-pattern=anonymize --verbose
"""

import importlib.util
from pathlib import Path
import sys
import types

import pytest


def _load(monkeypatch, root: Path, package: types.ModuleType, name: str):
    """Load ``<root>/<name>.py`` as a submodule of the synthetic package; removed again with the test."""
    spec = importlib.util.spec_from_file_location(f'{package.__name__}.{name}', root / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def make_instance(monkeypatch):
    """Build an ``IInstance`` whose recognizer and settings the test supplies; returns it with what it emitted."""
    root = Path(__file__).parents[2] / 'src/nodes/anonymize'
    package = types.ModuleType('_anonymize_failure_contract')
    package.__path__ = [str(root)]
    glb = types.ModuleType(package.__name__ + '.IGlobal')
    glb.IGlobal = type('IGlobal', (), {})
    monkeypatch.setitem(sys.modules, package.__name__, package)
    monkeypatch.setitem(sys.modules, glb.__name__, glb)
    monkeypatch.setitem(sys.modules, 'rocketlib', types.SimpleNamespace(Entry=object, IInstanceBase=object))
    _load(monkeypatch, root, package, 'anonymize')
    module = _load(monkeypatch, root, package, 'IInstance')

    def _make(handle_classifications, settings):
        instance = module.IInstance()
        assert instance._anonymize_error is None, 'the class default must exist before open() runs'
        emitted = []
        instance.IGlobal = types.SimpleNamespace(
            recognizer=types.SimpleNamespace(handleClassifications=handle_classifications)
        )
        instance.instance = types.SimpleNamespace(writeText=emitted.append)
        instance.settings = settings
        return instance, emitted

    return _make


def test_failed_classification_cannot_emit_on_flush(make_instance):
    """A failed ``writeClassifications`` makes ``flush()`` raise and emit nothing; ``open()`` resets it."""
    calls = []

    def fail(*args, **redaction):
        calls.append(redaction)
        raise RuntimeError('injected prediction failure')

    settings = types.SimpleNamespace(redactionStyle='mask', anonymizeChar='X', entityTypes=['person'])
    instance, emitted = make_instance(fail, settings)
    instance.open(None)
    instance.target_object_text = 'Alice Example'
    with pytest.raises(RuntimeError, match='prediction failure'):
        instance.writeClassifications({}, {}, {})
    assert calls == [{'redaction_style': 'mask', 'anonymize_char': 'X'}], 'the recognizer got this call redaction'
    with pytest.raises(RuntimeError, match='failed anonymization'):
        instance.flush()
    assert emitted == []
    instance.open(None)
    assert instance._anonymize_error is None


def test_a_redaction_setting_that_does_not_resolve_cannot_emit_on_flush(make_instance):
    """The call's redaction is read inside the guard: when it fails, the held text is still unredacted."""

    class Unresolved:
        """Settings whose every read fails, as a value that does not fit its definition does."""

        def __getattr__(self, name):
            raise ValueError(f'{name} does not resolve')

    def never_called(*args, **redaction):
        raise AssertionError('the recognizer must not run without a redaction')

    instance, emitted = make_instance(never_called, Unresolved())
    instance.open(None)
    instance.target_object_text = 'Alice Example'
    with pytest.raises(ValueError, match='redactionStyle does not resolve'):
        instance.writeClassifications({}, {}, {})
    with pytest.raises(RuntimeError, match='failed anonymization'):
        instance.flush()
    assert emitted == []


# =============================================================================
# flush may run more than once per object; close releases
# =============================================================================


def _redacting(make_instance):
    """An opened instance whose recognizer wraps the text it redacts in brackets; returns it with what it emitted."""
    settings = types.SimpleNamespace(redactionStyle='mask', anonymizeChar='X', entityTypes=['person'])
    instance, emitted = make_instance(None, settings)

    # The default-entity path redacts through process(); writeText ends in preventDefault()
    instance.IGlobal.recognizer.process = lambda text, labels, **redaction: f'[{text}]'
    instance.preventDefault = lambda: None
    instance.open(None)
    return instance, emitted


def test_each_text_is_redacted_and_emitted_once_however_often_the_node_is_flushed(make_instance):
    """Two flushes in a row emit the collected text once; a third emits only what arrived after them."""
    instance, emitted = _redacting(make_instance)

    # The first flush redacts and emits; the second has nothing new and emits nothing
    instance.writeText('Alice')
    instance.flush()
    instance.flush()
    assert emitted == ['[Alice]']

    # The node is ready for more: later text is redacted alone, never the earlier output again
    instance.writeText('Bob')
    instance.flush()
    assert emitted == ['[Alice]', '[Bob]']


def test_a_failed_classification_fails_one_flush_only(make_instance):
    """The flush after a failed classification raises; a second one has nothing to emit and does not fail."""
    instance, emitted = _redacting(make_instance)

    def fail(*args, **redaction):
        raise RuntimeError('injected prediction failure')

    # The classification fails, so its flush refuses to emit the unredacted text
    instance.IGlobal.recognizer.handleClassifications = fail
    instance.writeText('Alice Example')
    with pytest.raises(RuntimeError, match='prediction failure'):
        instance.writeClassifications({}, {}, {})
    with pytest.raises(RuntimeError, match='failed anonymization'):
        instance.flush()

    # That text is gone with the failed flush: a second flush emits nothing and does not raise
    instance.flush()
    assert emitted == []


def test_close_releases_the_text_even_when_no_flush_ran(make_instance):
    """A cancelled request skips the flush: close still drops the collected text, and nothing goes out."""
    instance, emitted = _redacting(make_instance)
    instance.writeText('Alice')

    # No flush ran; close releases what the object held
    instance.close()
    assert instance.target_object_text is None
    assert emitted == []


def test_flush_leaves_the_node_ready_for_more_input(make_instance):
    """Flush releases nothing: after it the node holds an empty text to collect into."""
    instance, _ = _redacting(make_instance)
    instance.writeText('Alice')
    instance.flush()
    assert instance.target_object_text == ''
