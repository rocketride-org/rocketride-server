"""
Tests for environment variable exfiltration fix in resolve_pipeline_env.

Validates that the allowlist-based restriction on ${VAR} expansion in
pipeline configs prevents sensitive env vars (AWS keys, DB URLs, tokens)
from being resolved, while still allowing approved ROCKETRIDE_ prefixed
variables.
"""

import json
import os
import pytest
from unittest.mock import patch

from ai.modules.task.pipeline import resolve_pipeline_env


class _FakeTask:
    """
    Minimal stand-in that delegates to the shared resolve_pipeline_env,
    using os.environ as the env dict (tests patch os.environ).
    """

    def _resolve_pipeline(self, pipeline):
        return resolve_pipeline_env(pipeline, dict(os.environ))


@pytest.fixture
def task():
    return _FakeTask()


# ==========================================================================
# Tests that BLOCKED (sensitive) vars are redacted
# ==========================================================================


class TestBlockedEnvVars:
    """Env vars outside the allowlist must be redacted."""

    @pytest.mark.parametrize(
        'var_name',
        [
            'AWS_SECRET_ACCESS_KEY',
            # Shares a prefix with ROCKETRIDE_ but is not it
            'ROCKET_DEBUG',
        ],
    )
    def test_sensitive_var_redacted(self, task, var_name):
        with patch.dict(os.environ, {var_name: 'super-secret-value'}):
            pipeline = {'leak': f'${{{var_name}}}'}
            result = task._resolve_pipeline(pipeline)
            assert result['leak'] == '<REDACTED>'
            assert 'super-secret-value' not in json.dumps(result)

    def test_unset_sensitive_var_still_redacted(self, task):
        """Even if the var is NOT in os.environ, it must be redacted -- not kept as placeholder."""
        pipeline = {'leak': '${AWS_SECRET_ACCESS_KEY}'}
        result = task._resolve_pipeline(pipeline)
        assert result['leak'] == '<REDACTED>'

    def test_mixed_allowed_and_blocked(self, task):
        env = {
            'ROCKETRIDE_HOST': 'localhost',
            'AWS_SECRET_ACCESS_KEY': 'AKIA...',
        }
        with patch.dict(os.environ, env):
            pipeline = {
                'host': '${ROCKETRIDE_HOST}',
                'secret': '${AWS_SECRET_ACCESS_KEY}',
            }
            result = task._resolve_pipeline(pipeline)
            assert result['host'] == 'localhost'
            assert result['secret'] == '<REDACTED>'

    def test_nested_pipeline_values(self, task):
        """Blocked vars inside nested structures must also be redacted."""
        with patch.dict(os.environ, {'DATABASE_URL': 'postgres://...'}):
            pipeline = {
                'schema': 2,
                'components': [
                    {'config': {'db': '${DATABASE_URL}'}},
                    {'config': {'safe': '${ROCKETRIDE_MODE}'}},
                ],
            }
            result = task._resolve_pipeline(pipeline)
            assert result['components'][0]['config']['db'] == '<REDACTED>'
            # ROCKETRIDE_MODE not in env -> keeps placeholder
            assert result['components'][1]['config']['safe'] == '${ROCKETRIDE_MODE}'

    def test_inline_mixed_text(self, task):
        """Blocked var embedded in a larger string is still redacted."""
        with patch.dict(
            os.environ,
            {
                'ROCKETRIDE_HOST': 'myhost',
                'AWS_SECRET_ACCESS_KEY': 'secret123',
            },
        ):
            pipeline = {'cmd': 'connect ${ROCKETRIDE_HOST} using ${AWS_SECRET_ACCESS_KEY}'}
            result = task._resolve_pipeline(pipeline)
            assert 'myhost' in result['cmd']
            assert 'secret123' not in result['cmd']
            assert '<REDACTED>' in result['cmd']


# ==========================================================================
# Edge-case and regression tests
# ==========================================================================


class TestEdgeCases:
    def test_dollar_without_brace(self, task):
        """A literal dollar sign without brace should be left alone."""
        pipeline = {'key': 'price is $100'}
        result = task._resolve_pipeline(pipeline)
        assert result['key'] == 'price is $100'

    def test_prefix_must_match_start(self, task):
        """A var like MY_ROCKETRIDE_X should NOT be allowed -- prefix must be at start."""
        with patch.dict(os.environ, {'MY_ROCKETRIDE_X': 'value'}):
            pipeline = {'key': '${MY_ROCKETRIDE_X}'}
            result = task._resolve_pipeline(pipeline)
            assert result['key'] == '<REDACTED>'


# ==========================================================================
# JSON injection prevention tests
# ==========================================================================


class TestJsonInjection:
    """
    Env var values containing JSON special characters must be escaped before
    being spliced into the serialised pipeline string, so an allowed env var's
    value stays one JSON string and never adds keys or values of its own.
    """

    def test_json_structure_injection_via_quotes(self, task):
        """
        Classic JSON injection: value tries to close the string and add a new key.
        Without escaping, `{"config": "<payload>"}` would become a structurally
        different JSON document with an extra key.
        """
        payload = '", "injected": true, "x": "'
        with patch.dict(os.environ, {'ROCKETRIDE_VAR': payload}):
            pipeline = {'config': '${ROCKETRIDE_VAR}'}
            result = task._resolve_pipeline(pipeline)
            # The result must be a dict with exactly one key; no injection occurred.
            assert list(result.keys()) == ['config']
            assert result['config'] == payload

    def test_tab_and_control_chars_are_escaped(self, task):
        payload = 'col1\tcol2\x08end'  # tab + backspace; null bytes are rejected by the OS
        with patch.dict(os.environ, {'ROCKETRIDE_DATA': payload}):
            pipeline = {'data': '${ROCKETRIDE_DATA}'}
            result = task._resolve_pipeline(pipeline)
            assert result['data'] == payload
