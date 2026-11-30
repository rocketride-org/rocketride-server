# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Standalone unit tests for the Landing.ai Extract node.

Covers the schema-upload decode path and the extractor's response mapping with
the landingai_ade SDK shadowed by the project mock. (Extract's end-to-end lane
behavior is additionally covered by the declarative "test" block in
services.extract.json.)
"""

from __future__ import annotations

import base64
import importlib
import sys
from pathlib import Path

_TEST_ROOT = Path(__file__).resolve().parents[2]  # nodes/test
# Import the node package as top-level `landing_ai` from source (see test_parse.py).
_PKG_ROOT = Path(__file__).resolve().parents[3] / 'src' / 'nodes'  # nodes/src/nodes
_MOCKS_DIR = _TEST_ROOT / 'mocks'


def _import_scoped():
    """Import the node + landingai_ade mock without leaking sys.path.

    Leaving nodes/src/nodes on sys.path would let a node dir whose name matches a
    real library (e.g. `weaviate`) shadow it for sibling tests on this xdist
    worker. We restore sys.path after importing; the modules stay in sys.modules.
    """
    saved = sys.path[:]
    sys.path.insert(0, str(_MOCKS_DIR))
    sys.path.insert(0, str(_PKG_ROOT))
    try:
        landingai_ade = importlib.import_module('landingai_ade')  # the mock
        extract_mod = importlib.import_module('landing_ai.extract.extract')
        base_mod = importlib.import_module('landing_ai.landing_ai_base')
    finally:
        sys.path[:] = saved
    return extract_mod, base_mod, landingai_ade.LandingAIADE


_extract_mod, _base_mod, LandingAIADE = _import_scoped()
Extractor = _extract_mod.Extractor
decode_data_url = _base_mod.decode_data_url
load_schema_from_data_url = _base_mod.load_schema_from_data_url
resolve_api_key = _base_mod.resolve_api_key


def _make_extractor(schema=None) -> Extractor:
    """Build an Extractor without running __init__ (which reads engine config)."""
    extractor = Extractor.__new__(Extractor)
    extractor._api_key = 'test-key'
    extractor._region = 'production'
    extractor._schema = schema or {'type': 'object', 'properties': {'summary': {'type': 'string'}}}
    extractor._schema_error = None
    return extractor


# --- schema upload decode -------------------------------------------------


def test_load_schema_from_base64_data_url() -> None:
    """A base64 data-url JSON Schema should decode and parse to a dict."""
    schema_json = '{"type":"object","properties":{"total":{"type":"number"}}}'
    b64 = base64.b64encode(schema_json.encode('utf-8')).decode('ascii')
    data_url = f'data:application/json;base64,{b64}'

    schema = load_schema_from_data_url(data_url)

    assert schema['type'] == 'object'
    assert schema['properties']['total']['type'] == 'number'


def test_decode_data_url_handles_bare_json() -> None:
    """A bare (non-data-url) JSON string should still decode to bytes."""
    raw, _mime = decode_data_url('{"a": 1}')
    assert raw == b'{"a": 1}'


def test_load_schema_rejects_invalid_json() -> None:
    """A non-JSON upload should raise a clear ValueError."""
    import pytest

    with pytest.raises(ValueError):
        load_schema_from_data_url('not json at all {{{')


def test_load_schema_rejects_non_object() -> None:
    """A valid-JSON-but-not-an-object upload should be rejected."""
    import pytest

    with pytest.raises(ValueError, match='must be a JSON object'):
        load_schema_from_data_url('[1, 2, 3]')


def test_load_schema_rejects_bad_base64() -> None:
    """An undecodable base64 data-url should become a clean ValueError, not binascii.Error."""
    import pytest

    with pytest.raises(ValueError):
        load_schema_from_data_url('data:application/json;base64,@@@not-base64@@@')


def test_load_schema_rejects_oversized() -> None:
    """A schema larger than the cap should be rejected before json parsing."""
    import pytest

    oversized = '{"x":"' + ('a' * (3 * 1024 * 1024)) + '"}'  # ~3 MB > 2 MB cap

    with pytest.raises(ValueError, match='too large'):
        load_schema_from_data_url(oversized)


def test_load_schema_rejects_deeply_nested() -> None:
    """Pathologically nested JSON (under the size cap) should not crash, just raise ValueError."""
    import pytest

    deep = '[' * 50000 + ']' * 50000  # ~100 KB, but blows the recursion limit when parsed

    with pytest.raises(ValueError):
        load_schema_from_data_url(deep)


# --- extraction mapping ---------------------------------------------------


def test_extract_returns_extraction_payload() -> None:
    """extract() should return the response.extraction data."""
    extractor = _make_extractor()

    result = extractor.extract('# Invoice\n\nTotal: $100', strict=False)

    assert result == {'summary': 'mock-extraction'}


def test_one_extractor_serves_calls_with_their_own_strict() -> None:
    """The strict flag is per call: one extractor (one control) sends each call's own value."""
    extractor = _make_extractor()

    extractor.extract('# one', strict=True)
    assert LandingAIADE.last_extract_kwargs['strict'] is True
    extractor.extract('# two', strict=False)
    assert LandingAIADE.last_extract_kwargs['strict'] is False


def test_extract_passes_markdown_string_and_schema() -> None:
    """extract() should hand the SDK the Markdown content directly and the schema/strict."""
    schema = {'type': 'object', 'properties': {'x': {'type': 'string'}}}
    extractor = _make_extractor(schema=schema)

    extractor.extract('# md content', strict=True)

    kwargs = LandingAIADE.last_extract_kwargs
    # ADE Extract takes the Markdown content directly — no temp file/Path.
    assert kwargs['markdown'] == '# md content'
    # schema is passed as a JSON string (a dict would be flattened to multipart keys -> 422).
    import json

    assert isinstance(kwargs['schema'], str)
    assert json.loads(kwargs['schema']) == schema
    assert kwargs['strict'] is True


def test_extract_empty_markdown_returns_empty() -> None:
    """extract() should short-circuit on empty markdown."""
    extractor = _make_extractor()
    assert extractor.extract('   ', strict=False) == {}


def test_extract_reraises_sdk_errors(monkeypatch) -> None:
    """extract() should log and propagate SDK failures, not return empty output."""
    import pytest

    extractor = _make_extractor()

    class _Boom:
        def extract(self, **kwargs):
            raise RuntimeError('sdk down')

    monkeypatch.setattr(_extract_mod, 'build_client', lambda *a, **k: _Boom())

    with pytest.raises(RuntimeError, match='sdk down'):
        extractor.extract('# md content', strict=False)


def test_extract_raises_on_deferred_schema_error() -> None:
    """A schema error captured at init should surface when extract() runs."""
    import pytest

    extractor = _make_extractor()
    extractor._schema_error = 'uploaded schema is not valid JSON'

    with pytest.raises(ValueError, match='not valid JSON'):
        extractor.extract('# md content', strict=False)


# --- credential resolution ------------------------------------------------


def test_resolve_api_key_reads_the_config_only(monkeypatch) -> None:
    """resolve_api_key uses the config key and never the process environment."""
    monkeypatch.setenv('ROCKETRIDE_LANDING_AI_APIKEY', 'env-key')
    assert resolve_api_key({'api_key': 'cfg-key'}) == 'cfg-key'
    assert resolve_api_key({'api_key': '   '}) is None
    assert resolve_api_key({}) is None

    monkeypatch.delenv('ROCKETRIDE_LANDING_AI_APIKEY', raising=False)
    assert resolve_api_key({}) is None


def test_the_validator_prefixes_a_message_once(monkeypatch) -> None:
    """A base-module error already carries 'Landing.ai Extract:'; the validator must not double it."""
    import types

    validator_mod = importlib.import_module('landing_ai.extract.IValidator')
    warned: list = []
    monkeypatch.setattr(validator_mod, 'warning', warned.append)
    monkeypatch.setattr(validator_mod, 'ensure_dependencies', lambda: None)
    monkeypatch.setattr(validator_mod, 'validate_credentials', lambda _config: 'no API key configured')
    validator = validator_mod.IValidator()
    validator.glb = types.SimpleNamespace(
        logicalType='landing_ai_extract',
        connConfig={'api_key': 'k', 'schema_file': 'data:application/json;base64,!!not-base64!!'},
    )
    validator.validateConfig()
    assert len(warned) == 2
    for message in warned:
        assert message.startswith('Landing.ai Extract: ')
        assert 'Landing.ai Extract: Landing.ai Extract:' not in message
    assert 'could not decode the uploaded schema' in warned[0]
    assert warned[1] == 'Landing.ai Extract: no API key configured'


# ---------------------------------------------------------------------------
# The instance's flush may run more than once per object
# ---------------------------------------------------------------------------


class _KeptAnswer:
    """Stand-in for ai.common.schema.Answer that keeps the value set on it."""

    def __init__(self, expectJson=False):
        """Start without a value."""
        self.value = None

    def setAnswer(self, value):
        """Keep the value."""
        self.value = value


def _flushing_instance(monkeypatch):
    """An opened Extract instance over a recording extractor, answers lane only.

    Returns:
        (instance, the Markdown each extraction was given, the results emitted).
    """
    import types

    instance_mod = importlib.import_module('landing_ai.extract.IInstance')
    extracted: list = []
    emitted: list = []

    class _Extractor:
        """Records each paid call instead of making it."""

        def extract(self, markdown, strict):
            """Record the Markdown and answer with the call's ordinal."""
            extracted.append(markdown)
            return {'call': len(extracted)}

    # Wire the instance to the recorder, an answers listener and this call's settings
    monkeypatch.setattr(instance_mod, 'Answer', _KeptAnswer)
    extractor = _Extractor()
    inst = instance_mod.IInstance.__new__(instance_mod.IInstance)
    inst.IGlobal = types.SimpleNamespace(extractor=lambda: extractor)
    inst._settings = types.SimpleNamespace(strict=False)
    inst.instance = types.SimpleNamespace(
        hasListener=lambda lane: lane == 'answers', writeAnswers=lambda answer: emitted.append(answer.value)
    )
    inst.beginInstance()
    inst.open(None)
    return inst, extracted, emitted


def test_each_markdown_is_extracted_once_however_often_the_node_is_flushed(monkeypatch) -> None:
    """Two flushes in a row make one paid call and emit once; a third extracts only what arrived after them."""
    inst, extracted, emitted = _flushing_instance(monkeypatch)

    # The first flush extracts; the second has nothing new: no call, no second result
    inst.writeText('# Invoice 1')
    inst.flush()
    inst.flush()
    assert extracted == ['# Invoice 1']
    assert emitted == [{'call': 1}]

    # Later Markdown is extracted alone by the next flush
    inst.writeText('# Invoice 2')
    inst.flush()
    assert extracted == ['# Invoice 1', '# Invoice 2']
    assert emitted == [{'call': 1}, {'call': 2}]


def test_an_object_with_no_markdown_gets_its_empty_result_once(monkeypatch) -> None:
    """The object's first flush still emits the documented empty extraction; a second emits nothing."""
    inst, extracted, emitted = _flushing_instance(monkeypatch)

    # No Markdown: no paid call, one empty result, and nothing from a repeated flush
    inst.flush()
    inst.flush()
    assert extracted == []
    assert emitted == [{}]
